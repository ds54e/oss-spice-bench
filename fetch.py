"""Validate the frozen contract offline or stage verified, public inputs."""
# SPDX-License-Identifier: Apache-2.0
import argparse
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
from urllib.parse import urlsplit
from urllib.request import urlopen

from verify import ACCURACY_GATES, PASSIVES, STEP0_PARITY, SCORERS

LICENSES = {"Apache-2.0", "MIT", "BSD-2-Clause", "BSD-3-Clause", "ISC", "CC0-1.0",
            "CC-BY-4.0", "ECL-2.0", "MPL-2.0", "GPL-2.0-only", "GPL-2.0-or-later",
            "GPL-3.0-only", "GPL-3.0-or-later", "CERN-OHL-P-2.0", "CERN-OHL-S-2.0",
            "CERN-OHL-W-2.0", "0BSD"}
ZAMS_SHA = "0f04b95c5cb205af9e65a942e43b5d669e171cbc8ede048e9e420278f21540d5"
NG_SHA = "894e649651f1838a14095e5a5439e7d3aa63e87ede14d283173fda4fcdef675f"
GROUPS = {"cohort_a_known": "KNOWN", "cohort_b_unseen": "UNSEEN"}
TT_LIBRARY = "libs.tech/ngspice/sky130.lib.spice"
OSDI_PATHS = {
    "prepare_bsim4_ecl.py": "pdk/prepare_bsim4_ecl.py",
    "bsim4_ecl.sha256": "pdk/bsim4_ecl.sha256",
    "osdi.h": "tests/osdi_mock/osdi_0_4.h",
}
PDK_TAG = "sky130-fa87f8f4bbcc7255b6f0c0fb506960f531ae2392"
V01_PUBLISHED_DECK_IDS = frozenset({
    "jku-cdac-12b-pex", "jku-adc-bridge", "embelon-opamp-pex",
    "openram-1k-sram", "tt09-tdc-rc-pex", "caravel-ring-osc",
})
V01_PUBLISHED_DECK_SHAS = frozenset({
    "32718d51cb61c9a342616d3a0dd0262a7629ca2250429c10069e14571e839787",
    "bfc3f5134af5af1d8bebe524203358b183af57943fc678e7a934c1a04380cc4e",
    "7d8c144d81d72728f1e37aa5b8bc2a2964c9144c9c7a96caabc60a4e1ae7fd16",
    "b9f28703cbf83dec696fecc4be95a5fc804d33853893ddb3246d0c3a245b089a",
    "a0375ba77815f818d7375578834db4232c1ceccd6256fbe3a82d84ef271b6ad7",
    "446143e8b6248937c8c42db9fb561c3a6312a48a8363b42b9a736c00be4e2a99",
})
V01_PUBLISHED_DECK_REPOS = frozenset({
    "iic-jku/sky130_sar-adc1",
    "iic-jku/sky130_adc_202311",
    "embelon/sky130_opamp",
    "vlsida/sky130_sram_macros",
    "13hihi31/tt09-analog-tdc",
    "efabless/caravel_mpw-one",
})


def detect_protocol(m):
    return "v0.2" if isinstance(m, dict) and m.get("schema_version") == "oss-spice-bench.manifest/2" else "v0.1"


def require(value, why):
    if not value:
        raise ValueError(why)


def valid_license(spdx):
    return isinstance(spdx, str) and spdx in LICENSES


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def https(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.hostname and not p.username and not re.search(r"\s", url)


def assets(m):
    sims = m["simulators"]
    yield "ngspice-47", sims["ngspice-47"]
    yield "zams", sims["zams"]
    osdi = sims["zams"]["osdi"]
    for item in osdi["inputs"]:
        yield item["name"], dict(item, commit=osdi["commit"],
                                 spdx_license=item.get("spdx_license", osdi["spdx_license"]),
                                 license_verified=item.get("license_verified", osdi["license_verified"]))
    pdk = m["pdk"]
    for item in pdk["archives"]:
        yield item["name"], dict(item, commit=pdk["commit"], spdx_license=pdk["spdx_license"],
                                 license_verified=pdk["license_verified"])
    for group in GROUPS:
        for deck in m["cohorts"][group]:
            for extra in deck.get("extra_includes", []):
                yield extra["name"], extra
            yield deck["id"], deck


def validate_recipe(d):
    recipe = d["recipe"]
    analysis = recipe["analysis"]
    require(analysis in ("sim", "dc", "op") and (analysis == "sim" or d["domain"] == "analog"),
            "invalid analysis")
    if "uic" in recipe:
        require(analysis == "sim" and type(recipe["uic"]) is bool,
                "uic must be a boolean for transient analysis only")
    require(isinstance(recipe["nodes"], int) and recipe["nodes"] > 0, "node count")
    require(type(recipe["pex"]) is bool and recipe["stimulus"].count("{asset}") == 1,
            "declare PEX and one {asset} include")
    extras = d.get("extra_includes", [])
    require(isinstance(extras, list) and
            sorted(re.findall(r"\{extra_[^}]*\}", recipe["stimulus"])) ==
            sorted(f"{{extra_{i}}}" for i in range(len(extras))), "extra include placeholders")
    require(not re.search(r"(?im)^\s*\.(control|end|option\w*|save|temp|tran)\b", recipe["stimulus"]),
            "runner owns controls, save, temperature and transient")
    opts = recipe["score"]
    fields = {"analog": {"currents", "sweep", "start_s"}, "switching": {"sample_times", "codes", "tclk_s", "start_s"},
              "oscillator": {"settle_time_s"}}
    require(set(opts) <= fields[d["domain"]] | {"vectors"}, "unknown scoring override")
    if "settle_time_s" in opts:
        require(0 <= opts["settle_time_s"] < recipe["stop_s"], "oscillator settle time")
    if "start_s" in opts:
        st_s = opts["start_s"]
        require(
            analysis == "sim" and isinstance(st_s, (int, float)) and not isinstance(st_s, bool)
            and math.isfinite(st_s) and 0 <= st_s < recipe["stop_s"],
            "invalid start_s",
        )
        if d["domain"] == "switching":
            require(st_s <= min(opts["sample_times"]), "start_s after first sample_time")
    require(isinstance(opts["vectors"], list) and opts["vectors"] and
            all(re.fullmatch(r"[a-z0-9_.():#-]+", v) for v in opts["vectors"]), "vectors")
    for k in ("currents", "codes"):
        require(set(opts.get(k, [])) <= set(opts["vectors"]), "undeclared signal")
    if analysis == "sim":
        require(not opts.get("currents") and not any(
            v.startswith("i(") or v.endswith("#branch") for v in opts["vectors"]),
            "no transient current gate")
        require(all(math.isfinite(recipe[k]) and recipe[k] > 0 for k in ("stop_s", "tmax_s")),
                "transient timing")
        if d["domain"] == "analog":
            require(type(recipe["intervals"]) is int and recipe["intervals"] > 0, "grid")
    if analysis == "dc":
        require(opts["sweep"], "DC sweep axis")
    if d["domain"] == "switching":
        require(math.isfinite(opts["tclk_s"]) and opts["tclk_s"] > 0 and opts["sample_times"] and
                all(0 <= x <= recipe["stop_s"] for x in opts["sample_times"]), "invalid samples")


def validate_images(dockerfile):
    base = re.findall(r"(?im)^\s*FROM\s+(\S+)", dockerfile)
    cli = re.findall(r"(?im)^\s*COPY\s+--from=(\S+)", dockerfile)
    for images, name in ((base, "ubuntu:24.04"), (cli, "public.ecr.aws/aws-cli/aws-cli:2.24.22")):
        require(len(images) == 1 and re.fullmatch(re.escape(name)+r"@sha256:[0-9a-f]{64}", images[0]),
                "Dockerfile requires a SHA-256 digest for "+name)


def cohort_repositories(decks):
    """Check repository declarations against the actual download paths."""
    repos = set()
    for deck in decks:
        for item in [deck, *deck.get("extra_includes", [])]:
            repo = item["repository"].removeprefix("https://github.com/")
            commit, source = item["commit"], item["source"]
            require(re.fullmatch(r"[\w.-]+/[\w.-]+", repo) and
                    item["repository"] == "https://github.com/"+repo and
                    re.fullmatch("[0-9a-f]{40}", commit or "") and source.strip() and
                    item["url"] == f"https://raw.githubusercontent.com/{repo}/{commit}/{source}",
                    "deck repository or revision")
            repos.add(repo.lower().removesuffix(".git"))
    return repos


def validate_manifest(m, *, protocol="v0.1"):
    if protocol == "auto":
        protocol = detect_protocol(m)
    if protocol == "v0.2":
        import verify_v02
        require(m.get("schema_version") == "oss-spice-bench.manifest/2"
                and bool(re.fullmatch(r"manifest-freeze-v(?:0\.[2-9]|[1-9]\d*\.\d+)(?:\.\d+)?", str(m.get("manifest_tag", ""))))
                and type(m.get("frozen")) is bool, "v0.2 schema or tag")
        require(m.get("accuracy_gates") == verify_v02.ACCURACY_GATES_V02 and m.get("step0_parity") == STEP0_PARITY,
                "v0.2 frozen numerical gates changed")
    else:
        require(m["schema_version"] == "oss-spice-bench.manifest/1"
                and m["manifest_tag"] == "manifest-freeze-v0.1"
                and type(m["frozen"]) is bool, "schema or tag")
        require(m["accuracy_gates"] == ACCURACY_GATES and m["step0_parity"] == STEP0_PARITY,
                "frozen numerical gates changed")
    pdk = m["pdk"]
    require([pdk[k] for k in ("name", "corner", "temperature_c", "vdd_v", "mc_mm_switch",
                              "mc_pr_switch")] == ["sky130A", "tt", 27, 1.8, 0, 0], "PDK settings")
    if protocol == "v0.1":
        require(m["passives"] == PASSIVES, "passive parity coverage or dimensions changed")
    else:
        require(isinstance(m.get("passives"), dict) and set(PASSIVES) <= set(m["passives"]),
                "v0.2 passives must cover all SKY130 parity families")
    require(pdk["commit"] == PDK_TAG and pdk["archive_root"] == "sky130A" and
            isinstance(pdk["archives"], list) and
            sorted(x["name"] for x in pdk["archives"]) == ["common.tar.zst", "sky130_fd_pr.tar.zst"],
            "SKY130A archives")
    for archive in pdk["archives"]:
        require(archive["url"] == "https://github.com/fossi-foundation/ciel-releases/releases/download/"
                +PDK_TAG+"/"+archive["name"], "PDK release URL")
    sims = m["simulators"]
    osdi = sims["zams"]["osdi"]
    require(valid_license(osdi["spdx_license"]), "OSDI: ambiguous or disallowed SPDX")
    require(isinstance(osdi["inputs"], list) and
            sorted(x["name"] for x in osdi["inputs"]) == sorted(OSDI_PATHS), "OSDI builder inputs")
    for item in osdi["inputs"]:
        require(item["url"] == f'https://raw.githubusercontent.com/ds54e/zams/{osdi["commit"]}/'
                'crates/zams-osdi/'+OSDI_PATHS[item["name"]], "OSDI source URL")
    if protocol == "v0.1":
        require(sims["xyce"]["status"] == "NOT_TESTED" and sims["zams"]["version"] == "v0.61.0"
                and sims["zams"]["sha256"] == ZAMS_SHA and sims["ngspice-47"]["sha256"] == NG_SHA,
                "simulator pin")
        require(sims["zams"]["commit"] == "v0.61.0" and sims["ngspice-47"]["commit"] == "47" and
                sims["zams"]["url"] == "https://github.com/ds54e/zams/releases/download/v0.61.0/zams-v0.61.0-linux-x86_64.tar.gz"
                and sims["ngspice-47"]["url"] == "https://downloads.sourceforge.net/project/ngspice/ng-spice-rework/47/ngspice-47.tar.gz",
                "release URL or tag")
    else:
        require(sims["ngspice-47"]["sha256"] == NG_SHA and sims["ngspice-47"]["commit"] == "47",
                "v0.2 ngspice anchor pin")
    require(set(m["cohorts"]) == GROUPS.keys() and m["selection_criteria"].strip(), "cohorts")
    a, b = (m["cohorts"][key] for key in GROUPS)
    if protocol == "v0.2":
        require(isinstance(a, list) and isinstance(b, list) and len(a) >= 2 and len(b) >= 3, "v0.2 cohort sizes")
        require(not any(d["id"] in V01_PUBLISHED_DECK_IDS for d in b),
                "v0.2 UNSEEN cannot reuse v0.1 published deck IDs")
        require(not any(
            (item.get("sha256") or "").lower() in V01_PUBLISHED_DECK_SHAS
            for d in b for item in (d, *(d.get("extra_includes") or ()))
        ), "v0.2 UNSEEN cannot reuse v0.1 published deck SHA-256 digests")
        require(cohort_repositories(b).isdisjoint(V01_PUBLISHED_DECK_REPOS),
                "v0.2 UNSEEN cannot reuse v0.1 published repositories")
    else:
        require(isinstance(a, list) and isinstance(b, list) and len(b) >= len(a) >= 3, "cohort balance")
    require(isinstance(m["rejected_candidates"], list) and
            all(row["reason"].strip() and row["id"].strip() for row in m["rejected_candidates"]),
            "rejection log")
    ids = {"sky130A", "decks"} | {d["id"]+".sp" for d in a+b}
    pending = []
    for name, asset in assets(m):
        require(re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", name) and name not in ids,
                "duplicate/unsafe id")
        ids.add(name)
        require(valid_license(asset["spdx_license"]), f"{name}: ambiguous or disallowed SPDX")
        require(type(asset["license_verified"]) is bool, "license verification")
        url, commit, digest = asset["url"], asset["commit"], asset["sha256"]
        if url is not None:
            require(https(url), f"{name}: HTTPS asset URL")
        if digest is not None:
            require(re.fullmatch("[0-9a-f]{64}", digest) and len(set(digest)) > 1, "invalid SHA-256")
        if commit is not None:
            require(commit == PDK_TAG or re.fullmatch(r"[0-9a-f]{40}|v?[0-9]+(?:\.[0-9]+)*", commit),
                    "mutable revision")
            if url:
                require(commit in url.split("/") or commit in url.split("/")[-1], "unpinned URL")
        if not (url and commit and digest and asset["license_verified"]):
            pending.append(name)
    require(cohort_repositories(a).isdisjoint(cohort_repositories(b)), "cohort repository overlap")
    for d in a+b:
        require(d["domain"] in SCORERS and re.fullmatch(r"[a-zA-Z0-9_-]+", d["id"]), "deck metadata")
        require(d.get("track", "core") in ("core", "stress_compat"), f"{d['id']}: invalid deck track")
        require("scale_m" not in d, f"{d['id']}: scale_m must be placed inside recipe, not top-level")
        if isinstance(d.get("recipe"), dict) and "scale_m" in d["recipe"]:
            sc_v = d["recipe"]["scale_m"]
            require(
                isinstance(sc_v, (int, float)) and not isinstance(sc_v, bool)
                and math.isfinite(sc_v) and sc_v > 0,
                f"{d['id']}: recipe.scale_m must be a positive finite number",
            )
        require(d.get("temperature_c", 27) == 27, "undeclared temperature")
        if d["recipe"] is None:
            pending.append(d["id"]+" recipe")
        else:
            validate_recipe(d)
            if protocol == "v0.2" and d["recipe"]["analysis"] == "sim":
                svs = list(d.get("supply_sources") or ()) + list(d["recipe"].get("supply_vectors") or ())
                # Require canonical i(<source>) syntax so it matches verify.read_raw() normalized keys!
                require(bool(svs) and all(
                    isinstance(v, str) and re.fullmatch(r"i\([a-z0-9_.:-]+\)", v)
                    for v in svs
                ), f"{d['id']}: v0.2 transient deck requires canonical i(<source>) supply_sources")
    if m["frozen"]:
        require(not pending, "incomplete freeze: "+", ".join(pending))
        root_df = Path(__file__).with_name("Dockerfile").read_text()
        validate_images(root_df)
        zams_df_path = Path(__file__).with_name("simulators") / "zams" / "Dockerfile"
        if protocol == "v0.2" and zams_df_path.is_file():
            dockerfile = zams_df_path.read_text()
            base = re.findall(r"(?im)^\s*FROM\s+(\S+)", dockerfile)
            require(len(base) == 1 and re.fullmatch(r"ubuntu:24\.04@sha256:[0-9a-f]{64}", base[0]),
                    "simulators/zams/Dockerfile requires a SHA-256 digest for ubuntu:24.04")
        else:
            dockerfile = root_df
        require(re.fullmatch("[0-9a-f]{40}", osdi["commit"]) and osdi["commit"] in dockerfile,
                "OSDI build revision")
        for item in osdi["inputs"]:
            directory = "osdi_src" if item["name"] == "osdi.h" else "osdi_build"
            require(f'{item["sha256"]}  /build/{directory}/{item["name"]}' in dockerfile,
                    "OSDI Dockerfile pin")
        return "FROZEN_READY"
    return "UNPINNED_TEMPLATE"


def check_mc(text):
    active = "\n".join(line.split("$ ", 1)[0].split(";", 1)[0] for line in text.splitlines()
                       if not line.lstrip().startswith("*"))
    for switch in ("mc_mm_switch", "mc_pr_switch"):
        values = re.findall(rf"(?i)\b{switch}\s*=\s*([^\s,]+)", active)
        require(values and all(re.fullmatch(r"0(?:\.0+)?", v) for v in values), switch+" must be 0")


def rewrite_openram(text):
    return re.sub(r"""(?im)^(\s*\.(?:inc(?:lude)?|lib)\s+["']?)/(?:[^/\s"']+/)*sky130[ab]?(?=/)""",
                  r"\1$PDK_ROOT/$PDK", text)


def passive_families(text):
    active = "\n".join(line.split("$ ", 1)[0].split(";", 1)[0] for line in text.splitlines()
                       if not line.lstrip().startswith("*"))
    low = active.lower()
    # Exclude Magic-generated local wrapper .subckt definitions (e.g. sky130_fd_pr__res_xhigh_po_0p35_6yx8z4_0)
    # whose bodies instantiate the real PDK model family. Match full SPICE tokens so hyphenated wrappers
    # never truncate onto a real PDK family prefix.
    local_defs = set(re.findall(r"(?m)^\s*\.subckt\s+sky130_fd_pr__((?:res|cap)_[^\s\(\),]+)", low))
    return set(re.findall(r"(?<![^\s\(\),])sky130_fd_pr__((?:res|cap)_[^\s\(\),]+)", low)) - local_defs


def staged_deck(deck, path):
    text = path.read_text()
    if deck.get("openram"):
        text = rewrite_openram(text)
    # Caravel ships a complete file. Only the runner may end the assembled deck.
    if deck["id"] == "caravel-ring-osc":
        text = re.sub(r"(?im)^[ \t]*\.end\s*\Z", "", text)
    return text


def render_stimulus(deck, root, text):
    replacements = {"{asset}": text}
    for i, extra in enumerate(deck.get("extra_includes", [])):
        replacements[f"{{extra_{i}}}"] = (root/extra["name"]).read_text()
    return re.sub(r"\{(?:asset|extra_\d+)\}", lambda match: replacements[match[0]],
                  deck["recipe"]["stimulus"])


def verify_staged(m, root, osdi=None, *, require_osdi=True):
    """Bind the runtime inputs to the same pins even when staging is separate."""
    root = Path(root)
    for name, asset in assets(m):
        path = root/name
        require(sha256(path) == asset["sha256"], "stale input: "+name)
        if "id" in asset:
            text = staged_deck(asset, path)
            require((root/(name+".sp")).read_text() == text, "modified deck: "+name)
    require((root/"sky130A"/TT_LIBRARY).is_file(), "missing TT library")
    if require_osdi:
        require(osdi is not None and Path(osdi).is_file() and Path(osdi).stat().st_size, "missing native OSDI")


def download(asset, target):
    target = Path(target)
    temp = target.with_name(target.name+".part")
    try:
        with urlopen(asset["url"], timeout=120) as response, temp.open("wb") as out:
            require(https(response.geturl()), "insecure redirect")
            shutil.copyfileobj(response, out)
        require(sha256(temp) == asset["sha256"], "SHA-256 mismatch: "+target.name)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def open_archive(path):
    if not str(path).endswith(".tar.zst"):
        with tarfile.open(path) as tar:
            yield tar
        return
    with subprocess.Popen(["zstd", "-dc", "--", path], stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            yield tar
        # tar can stop at its end marker before zstd validates the frame checksum.
        while proc.stdout.read(1 << 20):
            pass
        require(proc.wait() == 0, f"zstd failed: {path}")


def extract_pdk(archives, prefix, root):
    """Merge regular files under one PDK root, rejecting links and traversal."""
    if isinstance(archives, (str, Path)):
        archives = [archives]
    require(not root.is_symlink(), "unsafe PDK root")
    root = root.resolve()
    for archive in archives:
        with open_archive(archive) as tar:
            for item in tar:
                name = Path(item.name)
                require(not name.is_absolute() and ".." not in name.parts and
                        "\\" not in item.name and (item.isdir() or item.isfile()), "unsafe PDK member")
                if item.isdir() or not name.is_relative_to(prefix):
                    continue
                target = root/name.relative_to(prefix)
                require(target != root and target.resolve() == target, "unsafe PDK member")
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(item) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
    require((root/TT_LIBRARY).is_file(), "missing TT library")


def fetch(m, dest, *, protocol="auto"):
    require(validate_manifest(m, protocol=protocol) == "FROZEN_READY", "frozen manifest required")
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for name, asset in assets(m):
        path = dest/name
        download(asset, path)
        if "id" in asset:
            text = staged_deck(asset, path)
            sources = render_stimulus(asset, dest, text)
            check_mc(".param mc_mm_switch=0 mc_pr_switch=0\n"+sources)
            require(not re.search(r"(?im)^\s*\.(control|end|option\w*|save|temp|tran)\b", sources),
                    "asset must be a model/subcircuit include")
            missing = passive_families(sources) - m["passives"].keys()
            require(not missing, f"{name}: missing parity for {sorted(missing)}")
            (dest/(name+".sp")).write_text(text)
            deckdir = dest/"decks"/name
            deckdir.mkdir(parents=True, exist_ok=True)
            (deckdir/"deck.toml").write_text(
                f'corner = "tt"\ntemperature_c = {asset.get("temperature_c", 27)}\nvdd_v = 1.8\n')
    pdk = m["pdk"]
    extract_pdk([dest/x["name"] for x in pdk["archives"]], pdk["archive_root"], dest/pdk["name"])


def main():
    p = argparse.ArgumentParser()
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check-only", action="store_true")
    mode.add_argument("--fetch", action="store_true")
    p.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    p.add_argument("--dest", type=Path, default=Path("work/inputs"))
    p.add_argument("--protocol", choices=("auto", "v0.1", "v0.2"), default="auto")
    args = p.parse_args()
    try:
        m = json.loads(args.manifest.read_bytes())
        print(validate_manifest(m, protocol=args.protocol))
        if args.fetch:
            fetch(m, args.dest, protocol=args.protocol)
    except (ValueError, TypeError, KeyError, OSError, AttributeError, tarfile.TarError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
