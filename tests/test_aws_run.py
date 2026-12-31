import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import aws_run as a


class AWS(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(self._tmp.cleanup)
        self.ledger = Path(self._tmp.name) / "campaign-ledger.json"
        self.args = SimpleNamespace(run_id="x", s3_bucket="example-bucket", repo="https://example.org/osb",
                                    subnet="subnet", ami="ami", security_group="sg", profile="profile",
                                    resume=False, kill_test=False, max_budget_usd=25,
                                    campaign_ledger=self.ledger)

    def test_watchdog(self):
        body = a.user_data(self.args, "vm-1")
        self.assertEqual(body.splitlines()[0], "shutdown -h +360")
        self.assertIn("--budget-s 21600", body)
        self.assertIn("docker build -t osb .", body)
        self.assertIn("--memory-max 24G", body)
        self.assertNotIn("--build-arg", body)
        self.assertNotIn("UNPINNED", body)
        for fragment in ("swapoff -a", "size=6G", "docker build", "--deadline", "--cgroup",
                         "--s3-prefix s3://example-bucket/runs/x/vm-1"):
            self.assertIn(fragment, body)
        req = a.launch_request(self.args, body)
        self.assertEqual(req["InstanceType"], "m8a.2xlarge")
        self.assertEqual(req["IamInstanceProfile"], {"Name": "profile"})
        self.assertEqual(req["MaxCount"], 1)
        self.assertEqual(req["InstanceInitiatedShutdownBehavior"], "terminate")
        self.assertTrue(req["BlockDeviceMappings"][0]["Ebs"]["DeleteOnTermination"])
        self.assertEqual(req["MetadataOptions"]["HttpTokens"], "required")
        self.assertEqual(req["UserData"], "#!/bin/bash -e\n"+body)
        self.args.kill_test = True
        kill = a.launch_request(self.args, a.user_data(self.args, "vm-1"))
        self.assertTrue(kill["UserData"].startswith("#!/bin/bash -e\nshutdown -h +360\n"))

    def test_boot_stops_apt_and_waits_for_lock(self):
        body = a.user_data(self.args, "vm-1")
        startup = body.split("apt-get", 1)[0]
        for unit in ("apt-daily.timer", "apt-daily-upgrade.timer", "apt-daily.service",
                     "apt-daily-upgrade.service", "unattended-upgrades.service"):
            self.assertRegex(startup, "systemctl mask --now .*"+unit)
        self.assertIn("apt-get -o DPkg::Lock::Timeout=300 update", body)
        self.assertIn("apt-get -o DPkg::Lock::Timeout=300 install", body)
        subprocess.run(["bash", "-n"], input=body, text=True, check=True)

    def test_ubuntu_mappings(self):
        self.args.kill_test = True
        root = {"DeviceName": "/dev/sda1", "Ebs": {}}
        ephemeral = [{"VirtualName": "ephemeral"+str(n)} for n in range(2)]
        for mappings, ok in [([root, *ephemeral], True), (ephemeral, False),
                             ([root, {"DeviceName": "/dev/sdb", "Ebs": {}}], False),
                             ([dict(root, DeviceName="/dev/sdb")], False)]:
            ami = dict(RootDeviceName="/dev/sda1", BlockDeviceMappings=mappings)
            with patch("aws_run.aws", side_effect=[{"SecurityGroups": [{"IpPermissions": []}]},
                                                    {"Images": [ami]}]):
                if ok:
                    a.preflight(self.args)
                else:
                    with self.assertRaises(ValueError):
                        a.preflight(self.args)

    def test_launch_retries_same_token_poll_and_terminate(self):
        dropped = subprocess.TimeoutExpired("aws", 120)
        race = subprocess.CalledProcessError(1, "aws", stderr="InvalidInstanceID.NotFound")
        terminated = {"Reservations": [{"Instances": [{"State": {"Name": "terminated"}}]}]}
        events = [dropped, {"Instances": [{"InstanceId": "i"}]}, race, dropped, terminated, race, {}, {}]
        with patch("aws_run.aws", side_effect=events) as aws, patch("aws_run.time.sleep"):
            a.launch({"ImageId": "ami"}, False)
        calls = [c.args for c in aws.call_args_list]
        self.assertEqual(calls[0], calls[1])
        self.assertTrue(json.loads(calls[0][-1])["ClientToken"])
        self.assertEqual([c[1] for c in calls[2:]], ["describe-instances"]*3+["terminate-instances"]*2+["wait"])

    def test_all_launch_replies_lost_recover_by_token(self):
        dropped = subprocess.TimeoutExpired("aws", 120)
        events = [dropped]*6+[{"Reservations": []},
                              {"Reservations": [{"Instances": [{"InstanceId": "i-lost"}]}]}, {}, {}]
        with patch("aws_run.aws", side_effect=events) as aws, patch("aws_run.time.sleep"):
            with self.assertRaises(subprocess.TimeoutExpired):
                a.launch({}, False)
        token = json.loads(aws.call_args_list[0].args[-1])["ClientToken"]
        self.assertEqual(aws.call_args_list[6].args[-1], "Name=client-token,Values="+token)
        self.assertEqual(aws.call_args_list[-2].args, ("ec2", "terminate-instances", "--instance-ids", "i-lost"))

    def test_cleanup_deadlines(self):
        with patch("aws_run.subprocess.check_output", return_value="") as run:
            a.aws("ec2", "wait", "instance-terminated")
            self.assertGreater(run.call_args.kwargs["timeout"], 600)
            a.aws("ec2", "describe-instances")
            self.assertEqual(run.call_args.kwargs["timeout"], 120)
        with patch("aws_run.time.sleep") as sleep, patch("aws_run.leftovers", side_effect=[["vol"]]*2+[[]]):
            a.wait_for_cleanup()
            self.assertEqual(sleep.call_count, 2)
        with patch("aws_run.time.sleep"), patch("aws_run.leftovers", return_value=["vol"]):
            with self.assertRaisesRegex(RuntimeError, "vol"):
                a.wait_for_cleanup()

    def test_presigned_cache_only_for_preparation(self):
        self.args.resume = True
        digest = a.fetch.sha256("manifest.json")
        ref = f"refs/{digest}/"+("b"*64)+"-ref-a.json.gz"
        qualification = "1-deck-ngspice-klu-1e-3-8-0.json"
        keys = ["runs/x/vm-1/"+k for k in [ref, qualification, "2-timed.json", ref.replace(digest, "bad")]]
        with patch("aws_run.subprocess.check_output", return_value="https://example.org/signed?a=1&b=2") as sign, \
                patch("aws_run.subprocess.run") as put:
            url = a.resume_cache(self.args, "vm-2", keys)
        self.assertEqual(set(json.loads(put.call_args.kwargs["input"])), {ref, qualification})
        self.assertEqual(sign.call_count, 3)
        for call in sign.call_args_list:
            self.assertEqual(call.args[0][:3], ["aws", "s3", "presign"])
            self.assertLessEqual(int(call.args[0][-1]), 3600)
        body = a.user_data(self.args, "vm-2", cache_url=url)
        self.assertIn("--cache-url-file /work/cache-url", body)
        self.assertIn("'"+url+"'", body)
        self.assertEqual(a.iam_policy("example-bucket", "x")["Statement"][0]["Action"], "s3:PutObject")

    def test_policy_and_budget(self):
        statement, = a.iam_policy("example-bucket", "x")["Statement"]
        self.assertEqual(statement["Action"], "s3:PutObject")
        self.assertEqual(statement["Resource"], "arn:aws:s3:::example-bucket/runs/x/*")
        for run in ("*", "../", "a b"):
            with self.assertRaises(ValueError):
                a.iam_policy("example-bucket", run)
        for value in (0, 2, 25.01, float("nan")):
            with self.assertRaises(ValueError):
                a.check_budget(value)
        a.check_budget(25, 6)
        with self.assertRaises(ValueError):
            a.check_budget(25, 7)

    def test_kill_and_zero_ingress(self):
        self.args.kill_test = True
        self.assertNotIn("docker", a.user_data(self.args, "vm-1"))
        with patch("aws_run.aws", return_value={"SecurityGroups": [{"IpPermissions": [1]}]}):
            with self.assertRaises(ValueError):
                a.preflight(self.args)

    def test_s3_custom_hours_and_prior_reservations(self):
        self.args.hours = 12
        self.args.resume = True
        body = a.user_data(self.args, "vm-3")
        self.assertTrue(body.startswith("shutdown -h +720\n"))
        self.assertIn("+ 43190 ))", body)
        self.assertIn("--budget-s 43200", body)
        keys = ["runs/x/vm-1.reserved", "runs/x/vm-2.reserved"]
        # A legacy six-hour attempt and a 24-hour attempt cost $16.28 together.
        self.args.max_budget_usd = 23
        with patch("aws_run.preflight"), patch("aws_run.leftovers", return_value=[]), \
                patch("aws_run.objects", return_value=keys), patch("aws_run.launch") as launch, \
                patch("aws_run.aws", side_effect=[{}, {"Metadata": {"hours": "24"}}]):
            with self.assertRaisesRegex(ValueError, "insufficient"):
                a.execute(self.args)
            launch.assert_not_called()

    def test_finally_terminate(self):
        with patch("aws_run.aws", side_effect=[{"Instances": [{"InstanceId": "i"}]},
                                             RuntimeError("operator failure"), {}, {}]) as aws:
            with self.assertRaises(RuntimeError):
                a.launch({}, True)
            self.assertEqual(aws.call_args_list[-2].args, ("ec2", "terminate-instances", "--instance-ids", "i"))

    def test_fresh_rerun_once(self):
        base = ["runs/x/vm-1.reserved", "runs/x/vm-1/noisy.done", "runs/x/vm-1/complete.done"]
        with patch("aws_run.preflight"), patch("aws_run.leftovers", return_value=[]), \
                patch("aws_run.objects", side_effect=[[], base, base, base+["runs/x/rerun-2/complete.done"]]), \
                patch("aws_run.launch") as launch, patch("aws_run.aws"):
            a.execute(self.args)
            self.assertEqual(launch.call_count, 2)

    def test_resume_noisy_original_and_interrupted_rerun(self):
        self.args.resume = True
        original = ["vm-1.reserved", "vm-1/noisy.done", "vm-1/a-8.done"]
        completed = original+["vm-2.reserved", "vm-2/complete.done"]
        partial = completed+["rerun-3.reserved", "rerun-3/b-1-default.done", "rerun-3/noisy.done"]
        finished = partial+["rerun-4/complete.done"]
        for initial, final, label, included, excluded in [
                (original, completed, "vm-2", "a-8", "b-1-default"),
                (partial, finished, "rerun-4", "b-1-default", "a-8")]:
            lists = [["runs/x/"+k for k in group] for group in (initial, final, finished)]
            with patch("aws_run.preflight"), patch("aws_run.leftovers", return_value=[]), \
                    patch("aws_run.objects", side_effect=lists), patch("aws_run.launch") as launch, \
                    patch("aws_run.aws"):
                a.execute(self.args)
                launch.assert_called_once()
                body = launch.call_args.args[0]["UserData"]
                self.assertIn("runs/x/"+label, body)
                self.assertIn("--completed "+included, body)
                self.assertNotIn(excluded, body)

    def test_offline(self):
        with patch("sys.argv", ["aws_run.py", "--dry-run", "--s3-bucket", "example-bucket"]), \
                patch("aws_run.aws", side_effect=AssertionError), patch("builtins.print"):
            a.main()


class SSH(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root/"results"
        self.key = self.root/"private-key"
        self.argv = ["aws_run.py", "--transport", "ssh", "--instance-type", "c8a.2xlarge",
                     "--aws-profile", "zams-bench", "--project-tag", "zams-bench",
                     "--run-id", "preflight-001", "--key-name", "tokyo", "--ssh-key", str(self.key),
                     "--subnet", "subnet-1", "--security-group", "sg-1", "--ami", "ami-1",
                     "--out-dir", str(self.out), "--ngspice-only-preflight"]

    def ssh_args(self):
        self.key.touch()
        return SimpleNamespace(transport="ssh", ngspice_only_preflight=False, ssh_key=self.key,
                               ami="ami", security_group="sg", subnet="subnet", kill_test=False,
                               repo="https://example.org/osb")

    def test_public_freeze_tag(self):
        args = self.ssh_args()
        head, tag_object = "a"*40, "b"*40
        ref = "refs/tags/"+json.loads(Path("manifest.json").read_text())["manifest_tag"]
        for remote in (f"{head}\t{ref}\n", f"{tag_object}\t{ref}\n{head}\t{ref}^{{}}\n"):
            with patch("aws_run.subprocess.check_output", side_effect=["", head, head, remote]) as git:
                a.preflight(args)
            status, current, local, public = [c.args[0] for c in git.call_args_list]
            self.assertEqual(status[:3], ["git", "status", "--porcelain"])
            self.assertEqual(status[status.index("--")+1:], list((*a.BUILD_FILES, *a.BUILD_DIRS)))
            self.assertEqual(current[-1], "HEAD")
            self.assertEqual(local[-1], ref+"^{commit}")
            self.assertEqual(public, ["git", "ls-remote", "--tags", args.repo, ref, ref+"^{}"])

    def test_public_freeze_requires_https_repo(self):
        args = self.ssh_args()
        for args.repo in ("REQUIRED-repo", None, "http://example.org/osb"):
            with patch("aws_run.subprocess.check_output", side_effect=AssertionError), \
                    self.assertRaisesRegex(ValueError, "--repo"):
                a.preflight(args)

    def test_public_freeze_rejects_dirty_or_mismatched_inputs(self):
        args = self.ssh_args()
        head, other = "a"*40, "b"*40
        ref = "refs/tags/manifest-freeze-v0.1"
        for replies, error in [
                ([" M bench.py"], "dirty"),
                (["?? manifest.json"], "untracked"),
                (["", head, other], "HEAD"),
                (["", head, head, ""], "public tag"),
                (["", head, head, f"{other}\t{ref}"], "public tag"),
                (["", head, head, f"{head}\t{ref}\n{other}\t{ref}^{{}}"], "public tag")]:
            with self.subTest(replies=replies), patch("aws_run.subprocess.check_output", side_effect=replies), \
                    self.assertRaisesRegex(ValueError, error):
                a.preflight(args)

    def test_ngspice_preflight_before_tag(self):
        args = self.ssh_args()
        args.ngspice_only_preflight = True
        args.repo = "REQUIRED-repo"
        with patch("aws_run.verify_public_freeze_tag", side_effect=AssertionError):
            a.preflight(args)

    def test_offline_profiles_and_scripts(self):
        for mode, flags, host, tmpfs, limit, minutes in [
                (True, [], "c8a.2xlarge", "2G", "12G", 120),
                (True, ["--preflight-refs"], "c8a.2xlarge", "2G", "12G", 240),
                (True, ["--hours", "1"], "c8a.2xlarge", "2G", "12G", 60),
                (False, [], "m8a.2xlarge", "6G", "24G", 720),
                (False, ["--hours", "24"], "c8a.2xlarge", "2G", "12G", 1440)]:
            argv = (self.argv if mode else self.argv[:-1])+flags
            argv[argv.index("c8a.2xlarge")] = host
            with patch("sys.argv", argv+["--dry-run"]), patch("aws_run.aws", side_effect=AssertionError), \
                    patch("aws_run.subprocess.run", side_effect=AssertionError), \
                    patch("sys.stdout", new_callable=io.StringIO) as out:
                a.main()
            self.assertFalse(self.out.exists())
            req, pos = json.JSONDecoder().raw_decode(out.getvalue())
            self.assertNotIn("IamInstanceProfile", req)
            self.assertEqual(req["KeyName"], "tokyo")
            self.assertEqual(req["InstanceType"], host)
            self.assertEqual(req["UserData"].splitlines()[1], f"shutdown -h +{minutes}")
            self.assertIn(f"+ {minutes*60-10} ))", req["UserData"])
            self.assertEqual(req["InstanceInitiatedShutdownBehavior"], "terminate")
            tags = {r["ResourceType"]: r["Tags"] for r in req["TagSpecifications"]}
            self.assertEqual(set(tags), {"instance", "volume"})
            for entries in tags.values():
                self.assertIn(dict(Key="Project", Value="zams-bench"), entries)
            ebs = req["BlockDeviceMappings"][0]["Ebs"]
            self.assertEqual((ebs["VolumeType"], ebs["VolumeSize"], ebs["DeleteOnTermination"]),
                             ("gp3", 30, True))
            script = out.getvalue()[pos:].split("set -euo", 1)[1]
            for token in ("size="+tmpfs, "--memory-max "+limit, "--instance-type "+host,
                          "tar -xzf", "docker build -t osb .", "fetch.py --fetch", "bench.py --inputs"):
                self.assertIn(token, script)
            self.assertEqual("--ngspice-only-preflight" in script, mode)
            self.assertEqual("--preflight-refs" in script, "--preflight-refs" in flags)
            self.assertIn(f"--budget-s {minutes*60}", script)
            self.assertNotIn("git clone", script)
            self.assertNotIn("s3://", script)
            for body in (req["UserData"], "set -euo"+script):
                subprocess.run(["bash", "-n"], input=body, text=True, check=True)

    def test_ssh_lifecycle(self):
        self.key.write_text("private")
        for failure in (None, "upload", "remote", "download"):
            out = self.root/str(failure)
            argv = self.argv[:]
            argv[argv.index(str(self.out))] = str(out)
            instance = {"State": {"Name": "running"}, "PublicIpAddress": "192.0.2.1"}
            replies = [{"Reservations": []}, {"Instances": [{"InstanceId": "i-test"}]},
                       *[{"Reservations": [{"Instances": [instance]}]}]*2, {}, {}]
            events = []

            def run(cmd, **kwargs):
                self.assertEqual(os.environ["AWS_PROFILE"], "zams-bench")
                self.assertIn(str(self.key), cmd)
                if cmd[0] == "ssh" and "test -s" in cmd[-1]:
                    events.append("wait")
                    if len(events) == 1:
                        raise subprocess.CalledProcessError(255, cmd)
                    return
                if cmd[0] == "ssh":
                    events.append("remote")
                    self.assertEqual(kwargs["timeout"], 7200)
                    self.assertIn("docker build", kwargs["input"])
                    self.assertIn("--ngspice-only-preflight", kwargs["input"])
                elif "-r" in cmd:
                    events.append("download")
                    self.assertEqual(cmd[-1], str(out))
                    self.assertIn("ubuntu@192.0.2.1:/mnt/osb/preflight-001/", cmd[-2])
                    (out/"preflight_ngspice.json").write_text("{}")
                else:
                    events.append("upload")
                    self.assertEqual(cmd[0], "scp")
                    with tarfile.open(cmd[-2]) as tar:
                        expected_files = set(a.BUILD_FILES) | {
                            str(p) for d in a.BUILD_DIRS if Path(d).is_dir()
                            for p in Path(d).rglob("*")
                            if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")
                        }
                        self.assertEqual(set(tar.getnames()), expected_files)
                        self.assertNotIn(self.key.name, tar.getnames())
                        self.assertEqual(tar.extractfile("bench.py").read(), Path("bench.py").read_bytes())
                if events[-1] == failure:
                    raise subprocess.CalledProcessError(1, cmd)

            with self.subTest(failure=failure), patch.dict(os.environ), patch("sys.argv", argv), \
                    patch("aws_run.aws", side_effect=replies) as aws, patch("aws_run.time.sleep"), \
                    patch("aws_run.subprocess.run", side_effect=run), patch("sys.stderr", io.StringIO()):
                if failure:
                    with self.assertRaises(SystemExit):
                        a.main()
                else:
                    a.main()
                calls = [c.args for c in aws.call_args_list]
                self.assertEqual([c[:2] for c in calls], [("ec2", action) for action in
                    ("describe-instances", "run-instances", "describe-instances", "describe-instances",
                     "terminate-instances", "wait")])
                self.assertIn("Name=tag:Project,Values=zams-bench", calls[0])
                self.assertEqual(calls[-2][-1], "i-test")
                expected = ["wait", "wait", "upload"]
                if failure != "upload":
                    expected += ["remote", "download"]
                self.assertEqual(events, expected)

    def test_ssh_full_campaign_wall_timeout(self):
        args = SimpleNamespace(transport="ssh", ngspice_only_preflight=False,
                               ssh_key=self.key, out_dir=self.root, run_id="dry")
        (self.root/"complete.done").touch()
        for args.hours, expected in ((None, 43200), (9, 32400)):
            with patch("aws_run.wait_for_ssh", return_value="host"), patch("aws_run.subprocess.run") as run:
                a.ssh_campaign(args, "i-test", self.root/"archive", "script")
                self.assertEqual(run.call_args_list[1].kwargs["timeout"], expected)

    def test_invalid_hours_and_refs(self):
        for flags in (["--hours", "0"], ["--hours", "25"], ["--hours", "1.5"], ["--preflight-refs"]):
            with patch("sys.argv", self.argv[:-1]+["--dry-run"]+flags), \
                    patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                a.main()

    def test_ssh_input_checks_before_launch(self):
        for argv in (self.argv, self.argv+["--run-id", "x;id"], self.argv+["--resume"],
                     self.argv+["--key-name", ""]):
            with patch("sys.argv", argv), patch("aws_run.aws", side_effect=AssertionError), \
                    patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                a.main()

    def test_scored_launches_require_campaign_ledger(self):
        args_s3 = SimpleNamespace(run_id="x", s3_bucket="b", repo="https://example.org/osb",
                                  subnet="s", ami="a", security_group="g", profile="p",
                                  resume=False, kill_test=False, max_budget_usd=25, campaign_ledger=None)
        with patch("aws_run.preflight"), patch("aws_run.leftovers", return_value=[]), \
                patch("aws_run.objects", return_value=[]), patch("aws_run.launch") as launch:
            with self.assertRaisesRegex(ValueError, "campaign-ledger"):
                a.execute(args_s3)
            launch.assert_not_called()

        # Ledger cap rejection MUST happen BEFORE S3 put-object (zero orphaned .reserved)!
        ledger = self.root / "cap_ledger.json"
        a.v02_protocol.reserve_campaign_vm(ledger, campaign_id="p", vm_run_id="prev", hours=8, campaign_cap_usd=5.0)
        args_over = SimpleNamespace(run_id="x2", s3_bucket="b", repo="https://example.org/osb",
                                    subnet="s", ami="a", security_group="g", profile="p", project_tag="p",
                                    resume=False, kill_test=False, max_budget_usd=25,
                                    campaign_ledger=ledger, campaign_id="p", campaign_cap_usd=5.0)
        with patch("aws_run.preflight"), patch("aws_run.leftovers", return_value=[]), \
                patch("aws_run.objects", return_value=[]), patch("aws_run.aws") as aws_mock, \
                patch("aws_run.launch") as launch:
            with self.assertRaisesRegex(ValueError, "exceeds cap"):
                a.execute(args_over)
            aws_mock.assert_not_called()
            launch.assert_not_called()

        # S3 put-object failure MUST roll back ledger reservation so retry succeeds!
        ledger2 = self.root / "rb_ledger.json"
        args_rb = SimpleNamespace(run_id="x3", s3_bucket="b", repo="https://example.org/osb",
                                  subnet="s", ami="a", security_group="g", profile="p", project_tag="p",
                                  resume=False, kill_test=False, max_budget_usd=25,
                                  campaign_ledger=ledger2, campaign_id="p")
        with patch("aws_run.preflight"), patch("aws_run.leftovers", return_value=[]), \
                patch("aws_run.objects", return_value=[]), \
                patch("aws_run.aws", side_effect=RuntimeError("s3 down")), \
                patch("aws_run.launch") as launch:
            with self.assertRaisesRegex(RuntimeError, "s3 down"):
                a.execute(args_rb)
            launch.assert_not_called()
        self.assertEqual(json.loads(ledger2.read_text())["entries"], [])

        # S3 pair_tag isolation & __pycache__ exclusion in verify_public_freeze_tag
        with patch("aws_run.retry", side_effect=[{"Reservations": []}, {"Volumes": []}]) as r_mock:
            self.assertEqual(a.leftovers("proj", pair_tag="pair-xyce"), [])
            self.assertIn("Name=tag:Pair,Values=pair-xyce", r_mock.call_args_list[0].args)
            self.assertIn("Name=tag:Pair,Values=pair-xyce", r_mock.call_args_list[1].args)
        head = "a" * 40
        ref = "refs/tags/manifest-freeze-v0.2"
        with patch("aws_run.subprocess.check_output", side_effect=[
            "!! simulators/xyce/__pycache__/runcpython-312.pyc\n", head, head, f"{head}\t{ref}\n"
        ]):
            a.verify_public_freeze_tag("https://example.org/osb", "manifest-freeze-v0.2", ("bench.py", "simulators"))

    def test_v02_preflight_guest_script_c8a_default_and_aws_cli(self):
        from test_fetch import fixture
        import verify_v02 as v2

        m = fixture()
        m["schema_version"] = "oss-spice-bench.manifest/2"
        m["manifest_tag"] = "manifest-freeze-v0.2"
        m["accuracy_gates"] = dict(v2.ACCURACY_GATES_V02)
        for i, d in enumerate(m["cohorts"]["cohort_b_unseen"]):
            d["id"] = f"v02-unseen-{i}"
            d["repository"] = f"https://github.com/v02org{i}/unseen-repo-{i}"
            d["commit"] = f"{i:040x}"
            d["source"] = f"pex/u{i}.spice"
            d["url"] = f"https://raw.githubusercontent.com/v02org{i}/unseen-repo-{i}/{i:040x}/pex/u{i}.spice"
            d["sha256"] = f"{i + 1:064x}"
            d["extra_includes"] = []
        for d in m["cohorts"]["cohort_a_known"] + m["cohorts"]["cohort_b_unseen"]:
            d["domain"] = "analog"
            d["supply_sources"] = ["i(vdd)"]
            d["recipe"]["analysis"] = "sim"
            d["recipe"]["stop_s"] = 1.0
            d["recipe"]["tmax_s"] = 0.01
            d["recipe"]["uic"] = False
            d["recipe"]["score"] = {"vectors": ["v(x)"]}
        import re
        repo_root = Path(__file__).resolve().parent.parent
        osdi_cfg = json.loads((repo_root / "manifest_v02.json").read_bytes())["simulators"]["zams"]["osdi"]
        zdf = (repo_root / "simulators/zams/Dockerfile").read_text()
        m_rev = re.search(r"(?:rev=|ZAMS_COMMIT=)([0-9a-f]{40})", zdf)
        if m_rev and m_rev.group(1) != osdi_cfg["commit"]:
            old_rev = osdi_cfg["commit"]
            osdi_cfg["commit"] = m_rev.group(1)
            for inp in osdi_cfg["inputs"]:
                inp["url"] = inp["url"].replace(old_rev, m_rev.group(1))
        m["simulators"]["zams"]["osdi"] = osdi_cfg

        mf = self.root / "manifest.json"
        mf.write_text(json.dumps(m))
        key = self.root / "id_ed25519"
        key.write_text("k")
        ref_st = self.root / "ref_state.json.gz"
        ref_st.write_bytes(b"gz")
        args = SimpleNamespace(
            run_id="v02-test", s3_bucket="example-bucket", repo="https://example.org/osb",
            subnet="subnet", ami="ami", security_group="sg", profile="profile",
            transport="s3", protocol="v0.2", engines=["ngspice-47", "xyce"],
            resume=False, kill_test=False, max_budget_usd=25, hours=6,
            manifest_tag="manifest-freeze-v0.2", ref_only=True, ref_state=None,
            ngspice_only_preflight=False, preflight_refs=False,
        )
        old = Path.cwd()
        os.chdir(self.root)
        try:
            body = a.user_data(args, "vm-1")
            req = a.launch_request(args, body)
            self.assertEqual(req["InstanceType"], "c8a.2xlarge")
            self.assertIn("--memory-max 12G", body)
            self.assertIn("size=2G", body)
            self.assertIn("public.ecr.aws/aws-cli/aws-cli:2.24.22@sha256:", body)
            self.assertIn("fetch.py --fetch --protocol v0.2", body)
            self.assertIn("--ref-only", body)
            subprocess.run(["bash", "-n"], input=body, text=True, check=True)

            # Preflight accepts v0.2 manifest when protocol="v0.2"
            args_ssh = SimpleNamespace(
                **{**vars(args), "transport": "ssh", "ssh_key": key, "ref_state": ref_st,
                   "ngspice_only_preflight": True}
            )
            a.preflight(args_ssh)
            pf_script = a.ssh_script(args_ssh)
            self.assertIn("simulators/ngspice-47", pf_script)
            self.assertNotIn("simulators/xyce", pf_script)
            self.assertIn("--ref-state /home/ubuntu/ref_state.json.gz", pf_script)
            subprocess.run(["bash", "-n"], input=pf_script, text=True, check=True)
            # --ref-state over S3 MUST be rejected upfront in preflight()!
            args_s3_ref = SimpleNamespace(**{**vars(args), "ref_state": ref_st})
            with self.assertRaisesRegex(ValueError, "--ref-state requires --transport ssh"):
                a.preflight(args_s3_ref)
            # --slots-json validated, sha256sum checked & forwarded in guest_script!
            slots_f = self.root / "slots.json"
            slots_f.write_text(json.dumps({"slots_by_engine": {"zams": ["vx"], "xyce": ["reltol-1e-4-np4"]}}))
            args_slots = SimpleNamespace(**{**vars(args_ssh), "slots_json": Path("slots.json")})
            a.preflight(args_slots)
            sl_script = a.ssh_script(args_slots)
            self.assertIn("--slots-json slots.json", sl_script)
            self.assertIn("slots.json", a.build_files_for(args_slots))
            self.assertIn(a.fetch.sha256(slots_f), sl_script)
            subprocess.run(["bash", "-n"], input=sl_script, text=True, check=True)
            # v0.1 rejects --slots-json and non-default --manifest; local_known_k1_k2 enforces K<=2 + tie_breaks!
            with self.assertRaisesRegex(ValueError, "requires --protocol v0.2"):
                a.preflight(SimpleNamespace(**{**vars(args_slots), "protocol": "v0.1"}))
            bad_k = self.root / "bad_slots.json"
            bad_k.write_text(json.dumps({"selection_policy": "local_known_k1_k2", "slots_by_engine": {"zams": ["vx", "ax"]}}))
            with self.assertRaisesRegex(ValueError, "tie_breaks"):
                a.preflight(SimpleNamespace(**{**vars(args_ssh), "slots_json": Path("bad_slots.json")}))
            # --manifest manifest_v02.json forwarded to fetch.py, bench.py & build_files_for!
            mf2 = self.root / "manifest_v02.json"
            mf2.write_text(json.dumps(m))
            args_m2 = SimpleNamespace(**{**vars(args_ssh), "manifest": "manifest_v02.json"})
            a.preflight(args_m2)
            m2_script = a.ssh_script(args_m2)
            self.assertIn("--manifest manifest_v02.json", m2_script)
            self.assertIn("manifest_v02.json", a.build_files_for(args_m2))
            subprocess.run(["bash", "-n"], input=m2_script, text=True, check=True)
            with self.assertRaisesRegex(ValueError, "requires --protocol v0.2"):
                a.preflight(SimpleNamespace(**{**vars(args_m2), "protocol": "v0.1"}))
            with self.assertRaisesRegex(ValueError, "repo-relative"):
                a.manifest_relpath(SimpleNamespace(manifest="../escape.json"))
        finally:
            os.chdir(old)
