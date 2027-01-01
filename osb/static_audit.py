# SPDX-License-Identifier: Apache-2.0
"""osb/4 Zero-All simulator-blind static SPICE & PDK terminal-role graph auditor.

Hardened against 4-party adversarial code review (Carbon, Codex Fast, Opus 5.6):
- Zero simulator invocations; zero netlist auto-editing or node deletion.
- Full dependency-closure SHA-256 hashing across local `.include` / `.lib` design files.
- Iterative union-by-size Union-Find (safe on 200k+ node PEX decks, zero recursion overflow).
- Strict subcircuit scoping (rejects duplicate `.subckt`, mismatched `.ends <name>`,
  unclosed `.subckt`, nested `.subckt` clobbering, empty zero-device decks).
- KPEX escape-safe inline comment stripping (`\\$` and `$|` preserved verbatim).
- Enforces `.option scale=` / `rshunt=` / `gmin=` both at top level and inside `.subckt`
  (fail-closed on unevaluable `{expr}` shunt/gmin or unparseable scale).
- Separates voltage-source constraint edges from absolute ground (`0` / explicit root ports);
  floating voltage/current sources do NOT silently anchor disconnected components.
- PDK-aware terminal roles:
    * DEAD_CAP_ISLAND         -> QUARANTINE_DEAD_CAP_ISLAND (entire deck quarantined)
    * FLOATING_ACTIVE_GATE    -> CORE with has_floating_active_gate=True
    * HIGH_Z_SWITCHED         -> strict-DC component check (catches RC-filtered S&H nodes)
    * Floating passive R/L or isolated floating MOS bulk -> flagged explicitly
    * Unknown PDK subckt calls -> tracked explicitly (never silently shorted to hide islands)
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
from typing import Any

from .schema import assert_clean_public_text, require

OSB4_SCHEMA_VERSION = "osb/4"
OSB4_STATIC_AUDIT_VERSION = "osb4-static-audit/2"

STATIC_DISPOSITIONS = frozenset({
    "CORE",
    "CHALLENGE_HIGH_Z",
    "QUARANTINE_DEAD_CAP_ISLAND",
    "REJECTED_SYNTAX",
})

# Only literal SPICE ground `0` (and standard `gnd`) are unconditional global reference nodes
GROUND_NAMES = frozenset({"0", "gnd"})

_NUM_RE = re.compile(
    r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)(meg|mil|t|g|k|m|u|n|p|f|a)?$",
    re.IGNORECASE,
)
_SUFFIX_MULT = {
    None: 1.0,
    "t": 1e12,
    "g": 1e9,
    "meg": 1e6,
    "k": 1e3,
    "mil": 25.4e-6,
    "m": 1e-3,
    "u": 1e-6,
    "n": 1e-9,
    "p": 1e-12,
    "f": 1e-15,
    "a": 1e-18,
}

# PDK device-role pattern matchers (lowercased model/subckt names)
# Check ESD clamps (`nmoscl_2`, `nmoscl_4`, `esd*`) BEFORE `_MOS_PAT`!
_ESD_CLAMP_PAT = re.compile(r"(?:^|_)(?:nmoscl|pmoscl|esd)")
_MOS_PAT = re.compile(
    r"(?:^|_)(?:nfet|pfet|nmos|pmos|hv_nmos|hv_pmos|lv_nmos|lv_pmos|special_nfet|special_pfet|fet_|psp103)"
)
_CAP_PAT = re.compile(
    r"(?:^|_)(?:cap_|cmim|rfcmim|cmom|mim_m|var_poly|svaricap|vpp_|xc_|rfcmim)"
)
_RES_PAT = re.compile(
    r"(?:^|_)(?:res_|rhigh|rppd|rsil|rpoly|rm1|rm2|rm3|rm4|rm5|rmet|rdiff|xres)"
)
_IHP_3PIN_RES = frozenset({"rhigh", "rppd", "rsil"})
_BJT_PAT = re.compile(r"(?:^|_)(?:npn13g2|pnp|npn|vbic|bjt|hbt)")
_DIODE_PAT = re.compile(r"(?:^|_)(?:diode|dantenna|schottky|esd|ptap1|ntap1|subc|dpantenna)")
_IND_PAT = re.compile(r"(?:^|_)(?:inductor|ind_|rf_ind|inductor2|inductor3)")

# Allowed external PDK library path segments (strictly foundry model libs, never local design subckts)
_ALLOWED_PDK_LIB_MARKERS = (
    "/libs.tech/",
    "/libs.ref/",
    "sky130.lib.spice",
    "cornermoslv.lib",
    "cornermoshv.lib",
    "cornerhbt.lib",
    "cornerres.lib",
    "cornercap.lib",
    "cornerdio.lib",
)

MAX_VALID_MOS_DIM_M = 1e-3
MAX_EXPANDED_INSTANCES = 2_000_000


def parse_spice_number(raw: str) -> float | None:
    """Parse a literal SPICE engineering number (returns None for expressions/params)."""
    s = raw.strip().strip("\"'")
    if not s or "{" in s or "}" in s:
        return None
    m = _NUM_RE.match(s)
    if not m:
        return None
    val = float(m.group(1))
    suf = m.group(2).lower() if m.group(2) else None
    return val * _SUFFIX_MULT[suf]


def _strip_inline_comment(line: str) -> tuple[str, bool]:
    """Strip SPICE inline comments ($ or ;) outside quotes/braces while preserving KPEX `\\$` / `$|`."""
    in_quote: str | None = None
    brace_depth = 0
    n = len(line)
    for i, ch in enumerate(line):
        if in_quote:
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
        elif ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth = max(0, brace_depth - 1)
        elif brace_depth == 0 and i > 0 and line[i - 1].isspace():
            if ch == ";":
                return line[:i].rstrip(), False
            if ch == "$":
                # Preserve KPEX hierarchical pipe-escaped tokens like `$|net` or `$/net`
                nxt = line[i + 1] if i + 1 < n else ""
                if nxt in ("|", "/"):
                    continue
                return line[:i].rstrip(), True
    return line.rstrip(), False


def _tokenize_card(card: str) -> tuple[list[str], str | None]:
    """Tokenize a SPICE card preserving quotes and `{...}`; returns (tokens, syntax_error_or_None)."""
    tokens: list[str] = []
    cur: list[str] = []
    in_quote: str | None = None
    brace_depth = 0
    for ch in card:
        if in_quote:
            cur.append(ch)
            if ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"'):
            in_quote = ch
            cur.append(ch)
        elif ch == "{":
            brace_depth += 1
            cur.append(ch)
        elif ch == "}":
            if brace_depth == 0:
                return [], f"unmatched '}}' in card: {card[:80]}"
            brace_depth -= 1
            cur.append(ch)
        elif ch.isspace() and brace_depth == 0:
            if cur:
                tokens.append("".join(cur))
                cur = []
        else:
            cur.append(ch)
    if in_quote is not None:
        return [], f"unclosed quote {in_quote} in card: {card[:80]}"
    if brace_depth != 0:
        return [], f"unclosed '{{' in card: {card[:80]}"
    if cur:
        tokens.append("".join(cur))
    return tokens, None


def _looks_like_active_spice_card(line: str) -> bool:
    """Return True if line 0 looks like a SPICE directive or element card rather than a title."""
    s = line.lstrip()
    if not s or s.startswith("*") or s.startswith(";") or s.startswith("."):
        return True
    toks = s.split()
    if len(toks) >= 4 and toks[0][0].lower() in ("r", "c", "l", "v", "i", "m", "q", "d", "x"):
        # Heuristic: literal SPICE title rarely has exact element syntax with key=val or 4+ tokens starting with X/M/R/C + numbers
        if any("=" in t for t in toks[2:]) or parse_spice_number(toks[-1]) is not None:
            return True
    return False


def _join_continuations(text: str, *, skip_title: bool, syntax_errors: list[str]) -> tuple[list[str], bool]:
    """Join `+` continuation lines, detect orphan `+`, and detect inline `$` comments."""
    out: list[str] = []
    last_idx: int | None = None
    had_dollar = False
    for idx, raw in enumerate(text.splitlines()):
        s = raw.lstrip()
        if idx == 0 and skip_title and not _looks_like_active_spice_card(s):
            continue
        if not s or s.startswith("*") or s.startswith(";"):
            continue
        if s.startswith("+"):
            if last_idx is None:
                syntax_errors.append(f"orphan continuation line '+' at line {idx + 1}")
                continue
            cont, dflag = _strip_inline_comment(s[1:].strip())
            had_dollar = had_dollar or dflag
            if cont:
                out[last_idx] = out[last_idx] + " " + cont
            continue
        clean, dflag = _strip_inline_comment(s)
        had_dollar = had_dollar or dflag
        if clean:
            out.append(clean)
            last_idx = len(out) - 1
    return out, had_dollar


def _split_pos_and_kv(tokens: list[str]) -> tuple[list[str], dict[str, str]]:
    """Split tokens into positional tokens and key=value parameters.

    Note: In SPICE, `k=v` parameters may appear before or after positional subckt/model
    tokens on rare decks, except after explicit `params:` where everything is parameter scope.
    """
    merged: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "=" and merged and i + 1 < len(tokens):
            merged[-1] = merged[-1] + "=" + tokens[i + 1]
            i += 2
            continue
        if tok.endswith("=") and i + 1 < len(tokens):
            merged.append(tok + tokens[i + 1])
            i += 2
            continue
        if tok.startswith("=") and merged:
            merged[-1] = merged[-1] + tok
            i += 1
            continue
        merged.append(tok)
        i += 1

    pos: list[str] = []
    kv: dict[str, str] = {}
    after_params_kw = False
    for tok in merged:
        tl = tok.lower()
        if tl == "params:":
            after_params_kw = True
            continue
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv[k.lower()] = v
        elif not after_params_kw:
            pos.append(tok)
    return pos, kv


@dataclass
class _SubcktDef:
    name: str
    ports: list[str]
    cards: list[str] = field(default_factory=list)
    local_scale_m: float | None = None
    is_invalid: bool = False


def _classify_pdk_primitive(model_name: str) -> str:
    m = model_name.lower()
    if _ESD_CLAMP_PAT.search(m):
        return "diode"
    if _MOS_PAT.search(m):
        return "mos"
    if _CAP_PAT.search(m):
        return "cap"
    if _RES_PAT.search(m):
        return "res"
    if _BJT_PAT.search(m):
        return "bjt"
    if _DIODE_PAT.search(m):
        return "diode"
    if _IND_PAT.search(m):
        return "ind"
    return "unknown"


class _UnionFind:
    """Iterative union-by-size Union-Find with path halving (zero recursion limit risk)."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}
        self.size: dict[str, int] = {}

    def find(self, x: str) -> str:
        if x not in self.parent:
            self.parent[x] = x
            self.size[x] = 1
            return x
        root = x
        while self.parent[root] != root:
            root = self.parent[root]
        cur = x
        while self.parent[cur] != root:
            nxt = self.parent[cur]
            self.parent[cur] = root
            cur = nxt
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.size[ra] < self.size[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        self.size[ra] += self.size[rb]


def _is_allowed_pdk_lib(path_str: str) -> bool:
    low = path_str.replace("\\", "/").lower()
    return any(marker in low for marker in _ALLOWED_PDK_LIB_MARKERS)


def _load_cards_recursive(
    deck_path: Path,
    *,
    is_top: bool,
    active_stack: list[Path],
    loaded_hashes: dict[str, str],
    syntax_errors: list[str],
    had_dollar_box: list[bool],
    has_kpex_box: list[bool],
) -> list[str]:
    resolved = deck_path.resolve()
    if resolved in active_stack:
        syntax_errors.append(f"circular .include detected: {resolved.name}")
        return []
    raw_bytes = resolved.read_bytes()
    loaded_hashes[str(resolved)] = hashlib.sha256(raw_bytes).hexdigest()
    text = raw_bytes.decode("utf-8", errors="replace")
    if re.search(r"\\\$|\$\||[A-Za-z0-9_]\|[A-Za-z0-9_]", text):
        has_kpex_box[0] = True

    cards, had_dollar = _join_continuations(text, skip_title=is_top, syntax_errors=syntax_errors)
    if had_dollar:
        had_dollar_box[0] = True

    next_stack = active_stack + [resolved]
    expanded_cards: list[str] = []
    for card in cards:
        toks, tok_err = _tokenize_card(card)
        if tok_err:
            syntax_errors.append(tok_err)
            continue
        if not toks:
            continue
        head = toks[0].lower()
        if head in (".include", ".inc", ".lib") and len(toks) >= 2:
            inc_raw = toks[1].strip("\"'")
            if _is_allowed_pdk_lib(inc_raw):
                continue
            # `.lib <file> <corner>` for foundry PDK libs is skipped; local design `.include` must exist
            inc_path = Path(inc_raw)
            if not inc_path.is_absolute():
                inc_path = (resolved.parent / inc_path).resolve()
            if inc_path.is_file():
                if _is_allowed_pdk_lib(str(inc_path)):
                    continue
                if head == ".lib" and len(toks) >= 3:
                    # Non-PDK sectioned `.lib` requires section extraction; flag fail-closed if local
                    syntax_errors.append(f"unsupported local sectioned .lib directive: {inc_raw}")
                    continue
                expanded_cards.extend(
                    _load_cards_recursive(
                        inc_path,
                        is_top=False,
                        active_stack=next_stack,
                        loaded_hashes=loaded_hashes,
                        syntax_errors=syntax_errors,
                        had_dollar_box=had_dollar_box,
                        has_kpex_box=has_kpex_box,
                    )
                )
            else:
                if head == ".lib" and any(k in inc_raw.lower() for k in ("sky130", "sg13g2", "corner")):
                    continue
                syntax_errors.append(f"unresolved {head} target: {inc_raw}")
            continue
        expanded_cards.append(card)
    return expanded_cards


def _inspect_option_card(
    toks: list[str],
    *,
    shunt_violations: list[str],
    syntax_errors: list[str],
) -> float | None:
    """Inspect .option/.options card for scale and illegal permanent shunt (> 1e-12 S).

    Fails closed on unevaluable `{expr}` rshunt/gmin or unparseable scale.
    """
    _, kv = _split_pos_and_kv(toks[1:])
    found_scale: float | None = None
    if "scale" in kv:
        sv = parse_spice_number(kv["scale"])
        if sv is None or sv <= 0.0:
            syntax_errors.append(f"unparseable/non-positive .option scale={kv['scale']}")
        else:
            found_scale = sv
    if "rshunt" in kv:
        rv = parse_spice_number(kv["rshunt"])
        if rv is None or rv <= 0.0 or (1.0 / rv) > 1e-12:
            shunt_violations.append(f"rshunt={kv['rshunt']}")
    if "gmin" in kv:
        gv = parse_spice_number(kv["gmin"])
        if gv is None or gv < 0.0 or gv > 1e-12:
            shunt_violations.append(f"gmin={kv['gmin']}")
    return found_scale


def audit_spice_deck(
    deck_path: Path | str,
    *,
    pdk: str = "sky130",
    top_subckt: str | None = None,
    probe_nodes: list[str] | None = None,
    declared_high_z: bool = False,
    deck_id: str | None = None,
) -> dict[str, Any]:
    """Run simulator-blind static + PDK terminal-role graph audit on a SPICE deck.

    Never invokes any simulator and never modifies the input netlist.
    """
    path = Path(deck_path)
    require(path.is_file(), f"deck file not found: {path}")
    raw_bytes = path.read_bytes()
    deck_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    pdk_norm = pdk.strip().lower()
    did = deck_id or path.stem

    syntax_errors: list[str] = []
    shunt_violations: list[str] = []
    had_dollar_box = [False]
    has_kpex_box = [False]
    loaded_hashes: dict[str, str] = {}

    cards = _load_cards_recursive(
        path,
        is_top=True,
        active_stack=[],
        loaded_hashes=loaded_hashes,
        syntax_errors=syntax_errors,
        had_dollar_box=had_dollar_box,
        has_kpex_box=has_kpex_box,
    )
    closure_sha256 = hashlib.sha256(
        "\n".join(f"{k}:{v}" for k, v in sorted(loaded_hashes.items())).encode("utf-8")
    ).hexdigest()

    subckts: dict[str, _SubcktDef] = {}
    subckt_order: list[str] = []
    top_cards: list[str] = []
    global_nets: set[str] = set()
    scale_m: float = 1.0
    in_control = False
    stack: list[_SubcktDef] = []

    for card in cards:
        toks, tok_err = _tokenize_card(card)
        if tok_err:
            syntax_errors.append(tok_err)
            continue
        if not toks:
            continue
        head = toks[0].lower()

        if head == ".control":
            in_control = True
            syntax_errors.append("unsupported interactive .control block in static deck")
            continue
        if head == ".endc":
            in_control = False
            continue
        if in_control:
            continue

        if head == ".subckt":
            if stack:
                syntax_errors.append(f"unsupported nested .subckt inside {stack[-1].name}: {card[:80]}")
                stack.append(_SubcktDef(name="<nested>", ports=[], is_invalid=True))
                continue
            pos, _ = _split_pos_and_kv(toks[1:])
            if not pos:
                syntax_errors.append(f"malformed .subckt without name: {card[:80]}")
                continue
            name = pos[0].lower()
            if name in subckts:
                syntax_errors.append(f"duplicate .subckt definition: {name}")
                stack.append(_SubcktDef(name=name, ports=[], is_invalid=True))
                continue
            ports = [p.lower() for p in pos[1:]]
            sc = _SubcktDef(name=name, ports=ports)
            stack.append(sc)
            subckts[name] = sc
            subckt_order.append(name)
            continue

        if head == ".ends":
            if not stack:
                syntax_errors.append("unmatched .ends without opening .subckt")
                continue
            ended = stack.pop()
            if len(toks) >= 2 and not ended.is_invalid:
                end_name = toks[1].lower()
                if end_name != ended.name:
                    syntax_errors.append(f".ends name mismatch: opened {ended.name!r}, closed {end_name!r}")
            continue

        if stack:
            cur_sc = stack[-1]
            if not cur_sc.is_invalid:
                if head in (".opt", ".option", ".options"):
                    sc_scale = _inspect_option_card(
                        toks, shunt_violations=shunt_violations, syntax_errors=syntax_errors
                    )
                    if sc_scale is not None:
                        cur_sc.local_scale_m = sc_scale
                else:
                    cur_sc.cards.append(card)
            continue

        if head == ".global":
            for g in toks[1:]:
                global_nets.add(g.lower())
        elif head in (".opt", ".option", ".options"):
            top_scale = _inspect_option_card(
                toks, shunt_violations=shunt_violations, syntax_errors=syntax_errors
            )
            if top_scale is not None:
                scale_m = top_scale
        elif head.startswith("."):
            continue
        else:
            top_cards.append(card)

    if stack:
        syntax_errors.append(f"unclosed .subckt definition(s): {[s.name for s in stack]}")

    # Determine root cards + root boundary ports
    root_ports: set[str] = set()
    root_cards = list(top_cards)
    audited_root = "<top>"
    root_scale = scale_m
    if top_subckt is not None:
        key = top_subckt.strip().lower()
        if key not in subckts:
            syntax_errors.append(f"requested top_subckt {top_subckt!r} not found in deck")
        else:
            audited_root = key
            root_ports = set(subckts[key].ports)
            root_cards = list(subckts[key].cards)
            if subckts[key].local_scale_m is not None:
                root_scale = subckts[key].local_scale_m
    elif not top_cards and subckt_order:
        key = subckt_order[-1]
        audited_root = key
        root_ports = set(subckts[key].ports)
        root_cards = list(subckts[key].cards)
        if subckts[key].local_scale_m is not None:
            root_scale = subckts[key].local_scale_m

    uf_full = _UnionFind()    # R, L, V, active_dc, mos_channel
    uf_strict = _UnionFind()  # R, L, V, active_dc (NO mos_channel)

    all_nodes: set[str] = set()
    anchored_nodes: set[str] = set()  # Strictly ground `0` and explicit root_ports (NEVER floating V/I!)
    cap_nodes: set[str] = set()
    dc_passive_nodes: set[str] = set()
    active_gate_nodes: set[str] = set()
    active_cond_nodes: set[str] = set()
    active_bulk_nodes: set[str] = set()
    source_nodes: set[str] = set()
    unknown_subckt_nodes: set[str] = set()

    device_counts: dict[str, int] = defaultdict(int)
    pdk_models_used: set[str] = set()
    unknown_pdk_subckts: set[str] = set()
    bad_mos_dims: list[str] = []
    bad_2pin_rhigh: list[str] = []
    neg_cap_count = [0]
    has_parametric_dims = [False]
    expanded_instances = [0]

    def _norm_node(name: str, prefix: str, port_map: dict[str, str]) -> str:
        nl = name.lower()
        if nl in GROUND_NAMES:
            return "0"
        if nl in global_nets:
            return nl
        if nl in port_map:
            return port_map[nl]
        return f"{prefix}/{nl}" if prefix else nl

    def _register_node(n: str) -> None:
        all_nodes.add(n)
        if n == "0" or n in root_ports:
            anchored_nodes.add(n)

    def _check_mos_dims(
        inst_name: str, kv: dict[str, str], active_scale: float, *, pdk_micron_bare: bool = False
    ) -> None:
        for dim_key in ("w", "l"):
            if dim_key in kv:
                raw_dim = kv[dim_key].strip().strip("\"'")
                v = parse_spice_number(raw_dim)
                if v is None:
                    has_parametric_dims[0] = True
                else:
                    # SKY130 `X... sky130_fd_pr__*` subckts take bare dimensionless `w`/`l` in microns!
                    m_num = _NUM_RE.match(raw_dim)
                    has_unit_suffix = bool(m_num and m_num.group(2))
                    unit_scale = 1e-6 if (pdk_micron_bare and not has_unit_suffix and active_scale == 1.0) else active_scale
                    phys = v * unit_scale
                    if phys <= 0.0 or phys > MAX_VALID_MOS_DIM_M:
                        if len(bad_mos_dims) < 10:
                            bad_mos_dims.append(f"{inst_name}:{dim_key}={kv[dim_key]}(phys={phys:.3g}m)")

    def _connect_all(uf: _UnionFind, nodes: list[str]) -> None:
        if len(nodes) >= 2:
            head = nodes[0]
            for other in nodes[1:]:
                uf.union(head, other)

    def _expand(card_list: list[str], prefix: str, port_map: dict[str, str], depth: int, active_scale: float) -> None:
        if depth > 64:
            syntax_errors.append(f"subcircuit recursion depth > 64 at {prefix}")
            return
        for card in card_list:
            expanded_instances[0] += 1
            if expanded_instances[0] > MAX_EXPANDED_INSTANCES:
                syntax_errors.append(f"expanded instance limit ({MAX_EXPANDED_INSTANCES}) exceeded")
                return
            toks, tok_err = _tokenize_card(card)
            if tok_err or not toks:
                continue
            head = toks[0]
            if head.startswith("."):
                continue
            etype = head[0].lower()
            inst_full = f"{prefix}/{head.lower()}" if prefix else head.lower()
            pos, kv = _split_pos_and_kv(toks[1:])

            if etype == "c":
                if len(pos) < 2:
                    syntax_errors.append(f"malformed capacitor {inst_full}")
                    continue
                n1 = _norm_node(pos[0], prefix, port_map)
                n2 = _norm_node(pos[1], prefix, port_map)
                _register_node(n1)
                _register_node(n2)
                cap_nodes.update((n1, n2))
                device_counts["C"] += 1
                c_raw = pos[2] if len(pos) >= 3 else kv.get("c")
                if c_raw is not None:
                    cv = parse_spice_number(c_raw)
                    if cv is not None and cv < 0.0:
                        neg_cap_count[0] += 1
            elif etype in ("r", "l"):
                if len(pos) < 2:
                    syntax_errors.append(f"malformed {etype.upper()} element {inst_full}")
                    continue
                n1 = _norm_node(pos[0], prefix, port_map)
                n2 = _norm_node(pos[1], prefix, port_map)
                _register_node(n1)
                _register_node(n2)
                dc_passive_nodes.update((n1, n2))
                _connect_all(uf_full, [n1, n2])
                _connect_all(uf_strict, [n1, n2])
                device_counts[etype.upper()] += 1
            elif etype in ("v", "i", "b", "e", "g", "f", "h"):
                if len(pos) < 2:
                    syntax_errors.append(f"malformed source {inst_full}")
                    continue
                n1 = _norm_node(pos[0], prefix, port_map)
                n2 = _norm_node(pos[1], prefix, port_map)
                _register_node(n1)
                _register_node(n2)
                source_nodes.update((n1, n2))
                # Voltage sources constrain n1 <-> n2 (only anchor if one side reaches ground 0!)
                if etype in ("v", "e", "h"):
                    _connect_all(uf_full, [n1, n2])
                    _connect_all(uf_strict, [n1, n2])
                device_counts[etype.upper()] += 1
            elif etype == "m":
                if len(pos) < 5:
                    syntax_errors.append(f"malformed MOSFET {inst_full}")
                    continue
                d, g, s, b = (_norm_node(pos[i], prefix, port_map) for i in range(4))
                model = pos[4].lower()
                pdk_models_used.add(model)
                for n in (d, g, s, b):
                    _register_node(n)
                active_gate_nodes.add(g)
                active_cond_nodes.update((d, s))
                active_bulk_nodes.add(b)
                _connect_all(uf_full, [d, s])
                _check_mos_dims(inst_full, kv, active_scale)
                device_counts["MOS"] += 1
            elif etype == "q":
                if len(pos) < 4:
                    syntax_errors.append(f"malformed BJT {inst_full}")
                    continue
                # Strip trailing numeric area / `off` keywords before model name
                qpos = list(pos)
                while len(qpos) > 4 and (qpos[-1].lower() == "off" or parse_spice_number(qpos[-1]) is not None):
                    qpos.pop()
                model = qpos[-1].lower()
                pins = [_norm_node(p, prefix, port_map) for p in qpos[:-1]]
                pdk_models_used.add(model)
                for n in pins:
                    _register_node(n)
                # Electrical junctions: C, B, E (and optional substrate pin 4); do NOT short 5th thermal pin!
                elec_pins = pins[:4]
                active_cond_nodes.update(elec_pins)
                _connect_all(uf_full, elec_pins)
                _connect_all(uf_strict, elec_pins)
                device_counts["BJT"] += 1
            elif etype == "d":
                if len(pos) < 3:
                    syntax_errors.append(f"malformed diode {inst_full}")
                    continue
                n1 = _norm_node(pos[0], prefix, port_map)
                n2 = _norm_node(pos[1], prefix, port_map)
                pdk_models_used.add(pos[2].lower())
                _register_node(n1)
                _register_node(n2)
                active_cond_nodes.update((n1, n2))
                _connect_all(uf_full, [n1, n2])
                _connect_all(uf_strict, [n1, n2])
                device_counts["DIODE"] += 1
            elif etype in ("s", "w"):
                if len(pos) < 4:
                    syntax_errors.append(f"malformed switch {inst_full}")
                    continue
                n1 = _norm_node(pos[0], prefix, port_map)
                n2 = _norm_node(pos[1], prefix, port_map)
                _register_node(n1)
                _register_node(n2)
                active_cond_nodes.update((n1, n2))
                _connect_all(uf_full, [n1, n2])
                device_counts[etype.upper()] += 1
            elif etype == "x":
                if len(pos) < 2:
                    syntax_errors.append(f"malformed subckt call {inst_full}")
                    continue
                target = pos[-1].lower()
                call_pins = [_norm_node(p, prefix, port_map) for p in pos[:-1]]
                if target in subckts:
                    sc = subckts[target]
                    if len(call_pins) != len(sc.ports):
                        syntax_errors.append(
                            f"port mismatch on {inst_full} ({target}): call={len(call_pins)} def={len(sc.ports)}"
                        )
                        continue
                    child_map = dict(zip(sc.ports, call_pins))
                    child_scale = sc.local_scale_m if sc.local_scale_m is not None else active_scale
                    _expand(sc.cards, inst_full, child_map, depth + 1, child_scale)
                else:
                    pdk_models_used.add(target)
                    for n in call_pins:
                        _register_node(n)
                    role = _classify_pdk_primitive(target)
                    if role == "mos":
                        if len(call_pins) >= 4:
                            d, g, s, b = call_pins[0], call_pins[1], call_pins[2], call_pins[3]
                            active_gate_nodes.add(g)
                            active_cond_nodes.update((d, s))
                            active_bulk_nodes.add(b)
                            _connect_all(uf_full, [d, s])
                        elif len(call_pins) == 3:
                            d, g, s = call_pins[0], call_pins[1], call_pins[2]
                            active_gate_nodes.add(g)
                            active_cond_nodes.update((d, s))
                            _connect_all(uf_full, [d, s])
                        else:
                            syntax_errors.append(f"MOS primitive {inst_full} ({target}) has <3 pins")
                        _check_mos_dims(
                            inst_full,
                            kv,
                            active_scale,
                            pdk_micron_bare=target.startswith("sky130_fd_pr__"),
                        )
                        device_counts["MOS"] += 1
                    elif role == "cap":
                        cap_nodes.update(call_pins)
                        device_counts["CAP_PRIM"] += 1
                    elif role == "res":
                        if pdk_norm in ("ihp", "sg13g2", "ihp-sg13g2") and target in _IHP_3PIN_RES:
                            if len(call_pins) != 3:
                                if len(bad_2pin_rhigh) < 10:
                                    bad_2pin_rhigh.append(f"{inst_full}:{target}({len(call_pins)}p)")
                        dc_passive_nodes.update(call_pins[:2])
                        _connect_all(uf_full, call_pins[:2])
                        _connect_all(uf_strict, call_pins[:2])
                        # Optional 3rd pin is substrate/body well — mark active_bulk so it isn't flagged as dead cap
                        if len(call_pins) >= 3:
                            active_bulk_nodes.add(call_pins[2])
                        device_counts["RES_PRIM"] += 1
                    elif role == "bjt":
                        elec_pins = call_pins[:4]
                        active_cond_nodes.update(elec_pins)
                        _connect_all(uf_full, elec_pins)
                        _connect_all(uf_strict, elec_pins)
                        device_counts["BJT"] += 1
                    elif role == "diode":
                        active_cond_nodes.update(call_pins)
                        _connect_all(uf_full, call_pins)
                        _connect_all(uf_strict, call_pins)
                        device_counts["DIODE"] += 1
                    elif role == "ind":
                        dc_passive_nodes.update(call_pins[:2])
                        _connect_all(uf_full, call_pins[:2])
                        _connect_all(uf_strict, call_pins[:2])
                        if len(call_pins) >= 3:
                            active_bulk_nodes.add(call_pins[2])
                        device_counts["IND_PRIM"] += 1
                    else:
                        # Fail-closed visibility: do NOT blindly short unknown subckt pins!
                        unknown_pdk_subckts.add(target)
                        unknown_subckt_nodes.update(call_pins)
                        device_counts["X_UNKNOWN"] += 1
            else:
                device_counts[etype.upper()] += 1

    for p in root_ports:
        _register_node(p)

    _expand(root_cards, "", {}, 0, root_scale)

    total_devices = sum(device_counts.values())
    if total_devices == 0:
        syntax_errors.append("deck contains 0 circuit elements after expansion")

    # Connected components in G_full_dc and G_strict_dc
    full_comps: dict[str, list[str]] = defaultdict(list)
    strict_comps: dict[str, list[str]] = defaultdict(list)
    for n in all_nodes:
        full_comps[uf_full.find(n)].append(n)
        strict_comps[uf_strict.find(n)].append(n)

    strict_anchored_roots = {uf_strict.find(n) for n in anchored_nodes if n in all_nodes}
    full_anchored_roots = {uf_full.find(n) for n in anchored_nodes if n in all_nodes}

    dead_cap_islands: list[list[str]] = []
    floating_active_gates: list[str] = []
    floating_bulks: list[str] = []
    floating_passive_rl: list[list[str]] = []
    high_z_switched: list[str] = []

    # Check High-Z switched at strict-DC component level (catches RC-filtered switched nodes!)
    for sroot, smembers in strict_comps.items():
        if sroot in strict_anchored_roots:
            continue
        # Only nodes whose FULL-DC component IS anchored (i.e. DC path exists only via MOS channels)
        smset = set(smembers)
        if any(uf_full.find(n) in full_anchored_roots for n in smembers):
            if (smset & cap_nodes) and (smset & active_cond_nodes):
                high_z_switched.extend(sorted(n for n in smembers if n not in anchored_nodes))

    for comp_root, members in full_comps.items():
        if comp_root in full_anchored_roots:
            continue
        mset = set(members)
        has_active_cond = bool(mset & active_cond_nodes)
        has_active_gate = bool(mset & active_gate_nodes)
        has_active_bulk = bool(mset & active_bulk_nodes)
        has_unknown = bool(mset & unknown_subckt_nodes)
        has_source = bool(mset & source_nodes)
        has_cap = bool(mset & cap_nodes)
        has_dc_passive = bool(mset & dc_passive_nodes)

        if (
            not has_active_cond
            and not has_active_gate
            and not has_active_bulk
            and not has_unknown
            and not has_source
            and has_cap
        ):
            dead_cap_islands.append(sorted(members))
        elif has_active_gate and not has_active_cond and not has_unknown and not has_source:
            floating_active_gates.extend(sorted(n for n in members if n in active_gate_nodes))
        elif has_active_bulk and not has_active_cond and not has_active_gate and not has_unknown and not has_source:
            floating_bulks.extend(sorted(n for n in members if n in active_bulk_nodes))
        elif has_dc_passive and not has_active_cond and not has_active_gate and not has_unknown and not has_source:
            floating_passive_rl.append(sorted(members))

    dead_cap_islands.sort(key=lambda c: c[0])
    floating_active_gates = sorted(set(floating_active_gates))
    floating_bulks = sorted(set(floating_bulks))
    floating_passive_rl.sort(key=lambda c: c[0])
    high_z_switched = sorted(set(high_z_switched))

    # Validate probe nodes (reject unknown probes or probes on floating-gate components!)
    floating_gate_full_roots = {uf_full.find(n) for n in floating_active_gates}
    probe_set = {p.strip().lower() for p in (probe_nodes or []) if p.strip()}
    unknown_probes = sorted(p for p in probe_set if p not in all_nodes)
    probe_on_floating_gate = sorted(
        p for p in probe_set if p in all_nodes and uf_full.find(p) in floating_gate_full_roots
    )

    if bad_mos_dims:
        syntax_errors.append(f"out-of-range MOS dimension(s) (>1mm or <=0): {bad_mos_dims[:5]}")
    if bad_2pin_rhigh:
        syntax_errors.append(f"IHP 3-pin resistor instantiated with wrong pin count: {bad_2pin_rhigh[:5]}")
    if shunt_violations:
        syntax_errors.append(f"deck injects illegal permanent shunt (>1e-12 S): {shunt_violations}")
    if unknown_probes:
        syntax_errors.append(f"probe node(s) not present in expanded netlist: {unknown_probes}")
    if probe_on_floating_gate:
        syntax_errors.append(f"measured probe node is on a floating active gate component: {probe_on_floating_gate}")
    if floating_passive_rl:
        syntax_errors.append(f"disconnected passive R/L floating network(s): {[c[0] for c in floating_passive_rl[:5]]}")

    if syntax_errors:
        disposition = "REJECTED_SYNTAX"
    elif dead_cap_islands:
        disposition = "QUARANTINE_DEAD_CAP_ISLAND"
    elif declared_high_z:
        disposition = "CHALLENGE_HIGH_Z"
    else:
        disposition = "CORE"

    return {
        "schema_version": OSB4_SCHEMA_VERSION,
        "audit_version": OSB4_STATIC_AUDIT_VERSION,
        "deck_id": did,
        "pdk": pdk_norm,
        "deck_sha256": deck_sha256,
        "closure_sha256": closure_sha256,
        "audited_root": audited_root,
        "disposition": disposition,
        "zero_simulator_runs": True,
        "zero_netlist_edits": True,
        "node_count": len(all_nodes),
        "port_count": len(root_ports),
        "scale_m": root_scale,
        "dead_cap_island_count": len(dead_cap_islands),
        "dead_cap_island_sample": [c[0] for c in dead_cap_islands[:10]],
        "floating_active_gate_count": len(floating_active_gates),
        "floating_active_gate_sample": floating_active_gates[:10],
        "has_floating_active_gate": bool(floating_active_gates),
        "floating_bulk_count": len(floating_bulks),
        "floating_bulk_sample": floating_bulks[:10],
        "floating_passive_rl_count": len(floating_passive_rl),
        "high_z_switched_count": len(high_z_switched),
        "has_high_z_switched": bool(high_z_switched),
        "has_inline_dollar_comments": had_dollar_box[0],
        "has_kpex_escapes": has_kpex_box[0],
        "has_parametric_dims": has_parametric_dims[0],
        "negative_cap_count": neg_cap_count[0],
        "unknown_pdk_subckts": sorted(unknown_pdk_subckts),
        "device_counts": dict(sorted(device_counts.items())),
        "pdk_models_used": sorted(pdk_models_used),
        "syntax_errors": syntax_errors,
    }


def render_static_audit_md(records: list[dict[str, Any]], *, suite_id: str) -> str:
    """Render deterministic, hygiene-checked STATIC_AUDIT.md covering ALL dispositions."""
    by_disp: dict[str, int] = defaultdict(int)
    for r in records:
        disp = r["disposition"]
        require(disp in STATIC_DISPOSITIONS, f"unknown disposition: {disp!r}")
        by_disp[disp] += 1

    lines = [
        f"# Static Admission Audit (`{suite_id}` — `{OSB4_SCHEMA_VERSION}`)",
        "",
        "- **Zero-All Invariant**: `0` simulator runs used for admission; `0` netlist edits/deletions.",
        f"- **Total audited decks**: `{len(records)}` "
        f"(`CORE`: {by_disp['CORE']}, `CHALLENGE_HIGH_Z`: {by_disp['CHALLENGE_HIGH_Z']}, "
        f"`QUARANTINE_DEAD_CAP_ISLAND`: {by_disp['QUARANTINE_DEAD_CAP_ISLAND']}, "
        f"`REJECTED_SYNTAX`: {by_disp['REJECTED_SYNTAX']})",
        "",
        "| Deck | PDK | Disposition | Nodes | Dead-Cap Islands | Floating Active Gates | Flags | SHA-256 (12) |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | :--- | :--- |",
    ]
    for r in sorted(records, key=lambda x: (x["disposition"], x["deck_id"])):
        flags = []
        if r.get("has_floating_active_gate"):
            flags.append("floating_active_gate")
        if r.get("floating_bulk_count", 0) > 0:
            flags.append(f"floating_bulk={r['floating_bulk_count']}")
        if r.get("has_high_z_switched"):
            flags.append("high_z_switched")
        if r.get("has_inline_dollar_comments"):
            flags.append("inline_dollar")
        if r.get("has_kpex_escapes"):
            flags.append("kpex_escapes")
        if r.get("has_parametric_dims"):
            flags.append("param_dims")
        if r.get("negative_cap_count", 0) > 0:
            flags.append(f"neg_cap={r['negative_cap_count']}")
        if r.get("unknown_pdk_subckts"):
            flags.append(f"unknown_x={len(r['unknown_pdk_subckts'])}")
        if r.get("syntax_errors"):
            flags.append("syntax_err")
        flag_str = ", ".join(flags) if flags else "clean"
        lines.append(
            f"| `{r['deck_id']}` | `{r['pdk']}` | `{r['disposition']}` | {r['node_count']} | "
            f"{r['dead_cap_island_count']} | {r['floating_active_gate_count']} | "
            f"`{flag_str}` | `{r['deck_sha256'][:12]}` |"
        )
    out = "\n".join(lines) + "\n"
    assert_clean_public_text(out)
    return out
