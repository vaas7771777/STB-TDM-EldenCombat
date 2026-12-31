"""Rebuild the single-strike references used by Elden Combat (Python 3.10+)."""
import argparse
from collections import Counter, defaultdict
from configparser import ConfigParser
from pathlib import Path
import re
from statistics import mean
import struct

from hkx_reader import Clip

ROOT = Path(__file__).resolve().parents[1]
MOD = ROOT / "mods/Elden Combat"
OAR = MOD / "meshes/actors/character/animations/OpenAnimationReplacer"
HEADER = ROOT / "src/EldenCombat/src-stb/AttackWindows.inc"
# When every matching step is multi-hit, compare with the ordinary weapon
# of the same animation family, never with another multi-hit clip.
FAMILY = {
    "erdlc_lightgreatsword": "greatsword", "erdlc_backhandblade2h": "greatsword",
    "erdlc_lightgreatsword1h": "sword", "erdlc_backhandblade": "sword",
    "curvedsword": "sword",
}
HITS = {b"HitFrame", b"HitFrame.Left"}
SWINGS = {b"weaponSwing", b"weaponLeftSwing"}
WINDOW = {b"AttackWinStart", b"AttackWinStartLeft"}
JUMP = {b"STB_JumpCancelLight", b"STB_JumpCancelHeavy"}


def events(path):
    # Skyrim SE 64-bit Havok packfile. Local fixups point from the text
    # pointer at annotation+8 to a string in the same data section.
    raw = path.read_bytes()
    if b"preHitFrame\0" not in raw:
        return
    assert raw[16:18] == b"\x08\x01", path
    section, local, end = struct.unpack_from("<3I", raw, raw.index(b"__data__") + 20)
    for pointer, target in struct.iter_unpack("<II", raw[section + local:section + end]):
        if pointer == 0xFFFFFFFF:
            continue
        tag = raw[section + target:section + target + 32].split(b"\0", 1)[0]
        if tag in HITS or tag in SWINGS or tag in WINDOW or tag in JUMP:
            yield tag, struct.unpack_from("<f", raw, section + pointer - 8)[0]


def scan():
    records = defaultdict(set)
    counts = Counter()
    power_jumps = defaultdict(dict)
    for path in OAR.rglob("*.hkx"):
        tags = list(events(path))
        hits = [(tag, t) for tag, t in tags if tag in HITS]
        if not hits:
            continue
        assert 0 < sum(tag in SWINGS for tag, _ in tags) <= len(hits), path
        counts[len(hits)] += 1
        stem = path.stem.lower()
        if path.parent.name.startswith("DLC BackhandBlade ") and "jump" not in stem:
            # GroundReference uses a neutral clock for every tanto attack.
            assert abs(Clip(path.read_bytes()).dt * 60 - 1.) < .0001, path
        if "jump" in stem:
            if stem in ("jumpattackheavy", "stb_jumpattacklandheavy"):
                power_jumps[path.parent][stem] = sorted((tag, round(t, 5)) for tag, t in tags if tag in HITS or tag in SWINGS)
            if stem not in ("stb_jumpattacklandlight", "stb_jumpattacklandheavy"):
                continue
            heavy = stem.endswith("heavy")
            cancel = b"STB_JumpCancelHeavy" if heavy else b"STB_JumpCancelLight"
            window = min(t for tag, t in tags if tag == cancel)
            group = path.parents[1].name.removesuffix(" Jump")
            if group == "Pair":
                group = "Sword Pair"
            if group.startswith("Pair Jump "):
                group = "Kw Curvedsword Pair"
            kind = "jumpHeavy" if heavy else "jump"
        else:
            window = min(t for tag, t in tags if tag in WINDOW)
            assert window >= max(t for _, t in hits), path
            group = path.parent.name.removesuffix(" Sprint")
            if "sprint" in stem:
                kind = "runHeavy" if "power" in stem else "run"
            elif m := re.fullmatch(r"(.+) ((?:Light|Heavy|Left|Paired)\d+)( Charge)?", group):
                group = m[1]
                kind = m[2] + ("Charge" if m[3] else "")
            else:
                kind = "Heavy1" if "power" in stem else "Light1"
        key = group.lower().removeprefix("kw ").replace("dlc ", "erdlc_")
        # Match the runtime float for uncharged multi-hit totals. Rounding
        # these windows down can put the sprint just below its ground floor.
        precise = len(hits) > 1 and kind in ("Heavy1", "Heavy2")
        records[key, kind].add((len(hits), window if precise else round(window, 5)))
    # A full landing continues the airborne timeline. Switching clips must
    # preserve the same hits and swings, including jumps with two contacts.
    for folder, phases in power_jumps.items():
        assert phases["jumpattackheavy"] == phases["stb_jumpattacklandheavy"], folder
        if folder.parent.name == "Kw Colossalsword":
            assert sum(tag in HITS for tag, _ in phases["jumpattackheavy"]) == 1, folder
    print("Matched power jump air/landing pairs:", len(power_jumps))
    print("Clips by number of contacts:", dict(sorted(counts.items())))
    assert all(counts[i] for i in range(1, 5))
    return records


def paired_base(clips, group, counts, light, finish):
    """Distribute the whole cycle by configured step weights, not by recovery.

    All paired steps use one base, including steps with a single contact.
    Compare DPS against the normal solo series at default step settings.
    """
    def series(kind):
        length = int(counts.getfloat(kind, 0))
        for i in range(1, length + 1):
            (hits, duration), = clips[group, f"{kind}{i}"]
            yield hits, duration, 1 + .05 * (i - 1), finish if i == length else light

    pair = list(series("Paired"))
    if not pair:
        return 0.
    solo = list(series("Light"))
    solo_damage = sum(w * (t / ref if n > 1 else 1) for n, t, w, ref in solo)
    target_dps = solo_damage / sum(t for _, t, _, _ in solo)
    duration = sum(t for _, t, _, _ in pair)
    base = target_dps * duration / sum(w for _, _, w, _ in pair)
    for speed in (.72, .82, 1., 1.3):
        steps = [base * w / speed for _, _, w, _ in pair]
        assert all(b > a for a, b in zip(steps, steps[1:])), group
        assert abs(sum(steps) * speed / duration - target_dps) < 1e-6, group
    return base


def paired_rates():
    """Compare pose sampling intervals, independent of hit count and recovery.

    The original generator baked the left weapon reference into standing pairs
    only. STB then stretched those series by 1.4. The DLC clips use one clock.
    """
    samples = defaultdict(lambda: [[], []])
    for path in OAR.rglob("*.hkx"):
        stem = path.stem.lower()
        if stem not in ("dw1hm1hm_powerattack", "1hmlefthand_attackforwardsprint"):
            continue
        folder = path.parent.name
        group = re.sub(r" (?:Paired\d+|Pair Sprint)$", "", folder)
        if group == folder:
            continue  # Solo left-hand attack.
        key = group.lower().removeprefix("kw ").replace("dlc ", "erdlc_")
        samples[key]["sprint" in stem].append(Clip(path.read_bytes()).dt)

    rates = {}
    for key, (series, sprint) in samples.items():
        assert series and sprint, key
        # Mixed folders are named "Pair <right> <left>".
        left = key.split()[-1]
        references = {"sword": 1., "dagger": 1.3, "waraxe": .9, "mace": .8, "club": .8}
        reference = references.get(left, 1.)
        # Two HKX pose samples per 30 fps Bevy action frame. Use each file's
        # actual clock, including the distinct old axe and mace conversions.
        ground, run = mean(series) * 60, mean(sprint) * 60
        assert all(abs(t * 60 - ground) < .0001 for t in series), key
        assert all(abs(t * 60 - run) < .0001 for t in sprint), key
        if key.startswith("pair "):
            # The mixed set bakes the mean of the two weapon references into
            # both clips. Keep that common pace when swapping hands.
            avg = (references[key.split()[1]] + reference) / 2
            assert abs(ground * avg / reference - 1.4) < .0001 and abs(run * avg - 1) < .0001, key
            continue
        rates[key] = (ground / reference, run / reference)
    assert all(abs(a - b) < .0001 for a, b in zip(rates["mace"], rates["club"]))
    return rates


def render():
    clips = scan()
    rates = paired_rates()
    config = ConfigParser()
    config.read(MOD / "SKSE/Plugins/STB_EldenMovesets.ini", encoding="utf-8-sig")

    def get(group, kind, single=True):
        values = {t for n, t in clips[group, kind] if not single or n == 1}
        if len(values) > 1:
            raise ValueError((group, kind, values))
        return next(iter(values), 0.)

    def reference(group, kind):
        if not get(group, kind):
            group = FAMILY.get(group, group)
        cycle = get(group, kind)
        if not cycle:
            raise ValueError((group, kind))
        return cycle

    rows = ["// Generated by tools/attack_windows.py. Times in local clip seconds.",
            "// Class, light mean, finisher, quick, charged, sprint, jump, landing, full multi (solo, dual), paired base, first light total, paired rates (series, sprint), optional quick multi (solo, dual)."]
    for name in config.sections():
        count = int(config[name].getfloat("Light", 0))
        if not count or name == "fist" or not get(name, "Light1", False):
            continue
        lights = [get(name, f"Light{i}") for i in range(1, count + 1)]
        light = mean(v for v in lights[:-1] if v)
        family = FAMILY.get(name, name)
        finish = lights[-1] or get(family, f"Light{int(config[family].getfloat('Light'))}") or light
        fmt = lambda value: f"{value:.5f}f"
        def pair(a, b):
            return "{" + fmt(a) + ", " + fmt(b) + "}"
        fields = [f'"{name}"', fmt(light), fmt(finish)]
        for charged in (False, True):
            times = []
            for step in (1, 2):
                key = f"Heavy{step}" + ("Charge" if charged else "")
                source = name if get(name, key) else family
                cycle = reference(source, key)
                if charged:
                    cycle -= config[source].getfloat(f"ChargeToHeavy{step}") - config[source].getfloat(f"ChargeFromHeavy{step}")
                times.append(cycle)
            fields.append(pair(*times))
        for kind in ("run", "jump"):
            fields.append(pair(reference(name, kind), reference(name, kind + "Heavy")))
        fields.append(pair(get(name + " pair", "jump", False) or get(name, "jump", False),
                           get(name + " pair", "jumpHeavy", False) or get(name, "jumpHeavy", False)))
        # A partial release still plays the quick clip. Record the *other* endpoint
        # for smooth scaling when both the quick and charged variants are multi-hit.
        quick_multi = []
        for variant in (name, name + " dual"):
            times = []
            quick_times = []
            for step in (1, 2):
                key = f"Heavy{step}"
                group = variant if clips[variant, key] else name
                (contacts, window), = clips[group, key]
                quick_times.append(window if contacts > 1 else 0.)
                full = key + "Charge"
                multi = not get(group, key) and not get(group, full)
                times.append(get(group, full, False) if multi else 0.)
            fields.append(pair(*times))
            quick_multi.append(quick_times)
        base = paired_base(clips, name, config[name], light, finish)
        if name == "mace":
            # OAR swaps only the paired clips. Both routes use the same DLL row.
            override = clips.copy()
            for i in range(1, config[name].getint("Paired") + 1):
                override[name, f"Paired{i}"] = clips["club", f"Paired{i}"]
            assert fmt(paired_base(override, name, config[name], light, finish)) == fmt(base)
            assert clips["club pair", "jump"] == clips["mace pair", "jump"]
        (hits, duration), = clips[name, "Light1"]
        first = duration / (finish if count == 1 else light) if hits > 1 else 1.
        fields.extend((fmt(base), fmt(first), pair(*rates[name]) if base else "{}"))
        if any(any(times) for times in quick_multi):
            fields.extend("{%.9ff, %.9ff}" % tuple(times) for times in quick_multi)
        rows.append("{" + ", ".join(fields) + "},")
    return "\n".join(rows) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="replace the generated C++ table")
    args = parser.parse_args()
    output = render()
    if args.write:
        HEADER.write_text(output, encoding="utf-8", newline="\n")
    elif HEADER.read_text(encoding="utf-8") != output:
        raise SystemExit("Stale attack windows, run with --write")
    print("Checked", len(output.splitlines()) - 2, "movesets")
