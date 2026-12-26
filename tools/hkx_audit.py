"""Read-only STB Elden Combat HKX audit, Python 3.10+ and the local STB kit."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import struct
import sys

from hkx_reader import Clip, Pack, files
from hkx_profiles import ANIM, calibrate, equipment, sources, winner
from hkx_motion import (contact, contact_times, foot_drift, frame_at, interpolate, motion_signature,
                        landing_seam, pose, rebound_context, skeleton_indices, trajectory)

ROOT = Path(__file__).resolve().parents[1]
HANDS = {"WEAPON": "R", "SHIELD": "L", "NPC R Hand [RHnd]": "R", "NPC L Hand [LHnd]": "L"}
EPS = .0001
CONFIG = {}


def init(cal, rate):
    CONFIG.update(cal=cal, rate=rate)


def classify(path):
    name = path.stem.lower()
    if name.endswith("intro"):
        return "intro"
    if name == "dw_shieldadjustment":
        return "attachment"
    if name.startswith("stb_dodge"):
        return "dodge"
    if name.startswith("stb_jumpattackland"):
        return "short" if name.endswith("short") else "landing"
    if name.startswith("jumpattack"):
        return "air"
    return "ground" if "attack" in name else "locomotion"


def timeline(c, kind):
    errors, warnings = [], []
    if c.unsorted:
        warnings.append("out_of_order")
    if any(t < -EPS or t > c.duration+EPS for t, tag in c.events):
        errors.append("event_bounds")
    active = {}
    boxes, markers = defaultdict(list), defaultdict(list)
    for t, tag in c.events:
        if tag in ("HitFrame", "HitFrame.Left"):
            markers["L" if tag.endswith(".Left") else "R"].append(t)
        if not tag.startswith(("Collision_Add.", "Collision_Remove.")):
            continue
        match = re.match(r"Collision_(Add|Remove)\.Node\(([^)]+)\)", tag)
        if not match or match[2] not in HANDS:
            errors.append("unknown_collision_node")
            continue
        op, name = match.groups()
        if op == "Add":
            if name in active:
                errors.append("double_open")
            active[name] = t
        elif name not in active:
            errors.append("orphan_close")
        else:
            a = active.pop(name)
            if t <= a:
                errors.append("nonpositive_window")
            boxes[HANDS[name]].append((a, t, name))
    if active:
        errors.append("missing_close")
    hits = []
    for side in "RL":
        slots = boxes[side]
        if len(slots) != len(markers[side]):
            errors.append("hand_count_"+side)
        for i, t in enumerate(markers[side]):
            if i >= len(slots):
                continue
            start, end, node = slots[i]
            if not start-EPS <= t <= end+EPS:
                errors.append("marker_outside_"+side)
                continue
            lo = max(0., start-.16, (slots[i-1][1]+start)/2 if i else 0.)
            hi = min(c.duration, end+.16, (end+slots[i+1][0])/2 if i+1 < len(slots) else c.duration)
            hits.append((t, side, node, start, end, lo, hi))
    hits.sort()
    if kind in {"ground", "landing", "air"} and not hits:
        errors.append("missing_hit")
    if kind not in {"ground", "landing", "air"} and hits:
        errors.append("unexpected_hit")
    if hits:
        for key, limit, before in (("Collision_AttackStart", min(h[3] for h in hits), True),
                                   ("Collision_AttackEnd", max(h[4] for h in hits), False)):
            times = c.times(key)
            if len(times) != 1 or (times[0] > limit+EPS if before else times[0] < limit-EPS):
                errors.append(key)
        if not c.times("preHitFrame") or c.times("preHitFrame")[0] > hits[0][0]+EPS:
            errors.append("missing_or_late_pre_hit")
        for side, swing in (("L", "weaponLeftSwing"), ("R", "weaponSwing")):
            if markers[side] and (not c.times(swing) or min(c.times(swing)) > markers[side][0]+EPS):
                warnings.append("swing_"+side)
        if kind == "ground":
            for suffix in ("", "Left"):
                starts, ends = c.times("AttackWinStart"+suffix), c.times("AttackWinEnd"+suffix)
                if len(starts) != len(ends) or any(b <= a for a, b in zip(starts, ends)):
                    errors.append("combo_order")
            starts = c.times("AttackWinStart", "AttackWinStartLeft")
            if not starts or min(starts)+EPS < hits[-1][0]:
                errors.append("combo_before_last_or_absent")
            elif min(starts)+EPS < max(h[4] for h in hits):
                warnings.append("combo_overlaps_collision")
            if not c.times("STB_EC_RootMotion"):
                warnings.append("no_root_marker")
        if kind != "air":
            for t in c.times("STB_EC_MoveCancel", "STB_JumpCancelMove", "attackStop", "PowerAttackStop"):
                if t+EPS < hits[-1][0]:
                    errors.append("exit_before_last_hit")
    return errors, warnings, hits


def validate_transforms(c):
    # Also examine tracks not used in the forward kinematics, including fingers.
    max_error = 0.
    for values in struct.iter_unpack("<12f", c.pose):
        if not math.isfinite(sum(values)):
            raise ValueError("nonfinite transform")
        x, y, z, w = values[4:8]
        max_error = max(max_error, abs(x*x+y*y+z*z+w*w-1))
    return max_error


def analyze(raw, path, cal, rate):
    c = Clip(raw)
    if c.tracks not in (97, 99):
        raise ValueError(f"unrecognised binding ({c.tracks} tracks)")
    kind = classify(path)
    right, left = equipment(path)
    errors, warnings, hits = timeline(c, kind)
    q_error = validate_transforms(c)
    if q_error > .01:
        errors.append("quaternion_length")
    motion, times = trajectory(c)
    if kind in {"ground", "dodge"} and not times:
        errors.append("missing_motion")
    if times and (times[0] > EPS or abs(times[-1]-c.duration) > EPS):
        warnings.append("motion_endpoints")
    if any(b <= a for a, b in zip(times, times[1:])):
        warnings.append("repeated_motion_key")
    if not all(math.isfinite(sum(p)) for p in motion):
        raise ValueError("invalid root motion")
    adj = cal["adjust"].get(left, cal["adjust"]["vanilla"]) if any(h[2] == "SHIELD" for h in hits) else None
    world, sharp, snap = pose(c, cal, motion, adj)
    results = []
    for i, (t, side, node, start, end, lo, hi) in enumerate(hits):
        cls = right if side == "R" else left
        if (cls == "Fist") != node.startswith("NPC"):
            errors.append("collision_node_type")
        bone = cal["names"].index({"WEAPON": "Weapon", "SHIELD": "Shield"}.get(node, node))
        window = (start, t, end)
        frames = [(time, frame_at(c, cal, motion, bone, adj, time))
                  for time in contact_times(window, (lo, hi), rate)]
        base = interpolate(motion, t/c.dt)
        hit = contact(frames, cal["model"].get(cls), base, window)
        variants = cal.get("variants", {}).get(cls, {})
        if cls == "Dagger" and not ("Pair" in path.as_posix() or "Power" in path.name or "Heavy" in path.as_posix()):
            variants = {}  # no standalone forward-grip tanto light series
        if variants:
            alternate = {}
            hit["variants"] = {}
            for label, sections in variants.items():
                key = tuple(map(tuple, sections))
                if key not in alternate:
                    check = contact(frames, sections, base, window)
                    alternate[key] = [check["result"], round(check["front"], 2), round(check["sector"], 2),
                                      round(check["clearance"], 2), round(check["tall_clearance"], 2)]
                hit["variants"][label] = alternate[key]
        previous = next((h for h in reversed(results) if h["side"] == side), None)
        if previous is not None:
            hit["same_hand_gap_ms"] = 1000*(start-previous["end"])
        hit.update(index=i+1, marker=t, side=side, node=node, start=start, end=end, weapon=cls)
        results.append(hit)
    limit = min(c.times("STB_EC_MoveCancel", "AttackWinStart", "AttackWinStartLeft", "attackStop") or [c.duration])
    drift = foot_drift(c, world, limit) if times and kind in ("ground", "dodge") else None
    signature = motion_signature(c, skeleton_indices(cal))
    def values(prefix):
        result = [float(tag[len(prefix):]) for _, tag in c.events if tag.startswith(prefix)]
        if any(not math.isfinite(value) or value < 0 for value in result):
            raise ValueError(f"invalid {prefix} value")
        return result

    return dict(kind=kind, right=right, left=left, frames=c.frames, tracks=c.tracks, duration=c.duration,
                pose_id=c.pose_id, signature=signature, errors=sorted(set(errors)), warnings=sorted(set(warnings)),
                peak_rotation=sharp, rebound=snap, rebound_context=rebound_context(world, snap, c.dt),
                quaternion_sq_error=q_error, contacts=results, drift=drift,
                motion_keys=len(times), displacement=motion[-1], cutoff=limit,
                markers=len(c.times("HitFrame", "HitFrame.Left")), annotations=len(c.events),
                windows=sum(tag.startswith("Collision_Add.") for _, tag in c.events),
                combo=c.times("AttackWinStart", "AttackWinStartLeft"),
                cancel=c.times("STB_EC_MoveCancel", "STB_JumpCancelMove"),
                air_hit_end=values("STB_JumpAirHitEnd:"), jump_offset=values("STB_JumpPhaseOffset:"))


def measure(item):
    file, rel, digest = item
    try:
        raw = file.read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("changed after inventory")
        return analyze(raw, rel, CONFIG["cal"], CONFIG["rate"])
    except (ValueError, KeyError, IndexError, struct.error, OverflowError, ZeroDivisionError, StopIteration) as error:
        return dict(kind="invalid", errors=[f"{type(error).__name__}: {error}"], warnings=[], contacts=[])


def jump_check(rows, paths, cal):
    by_path = {p: row for row in rows for p in row["paths"]}
    checked = []
    for name, air in by_path.items():
        if air["kind"] != "air":
            continue
        p = Path(name)
        move = p.stem.removeprefix("JumpAttack")
        land = by_path.get((p.parent/f"STB_JumpAttackLand{move}.hkx").as_posix())
        short = by_path.get((p.parent/f"STB_JumpAttackLand{move}Short.hkx").as_posix())
        pair = dict(path=name, problems=[])
        if not land or not short or land["kind"] == "invalid" or short["kind"] == "invalid":
            pair["problems"].append("missing_phase")
        else:
            def sequence(row):
                return [(v["side"], round(v["marker"], 4), round(v["start"], 4), round(v["end"], 4))
                        for v in row["contacts"]]
            if sequence(land) != sequence(air):
                pair["problems"].append("timing_diff")
            if short["contacts"]:
                pair["problems"].append("short_repeats_hit")
            if len(air["air_hit_end"]) != 1 or (air["contacts"] and
                    abs(air["air_hit_end"][0]-max(h["end"] for h in air["contacts"])) > EPS):
                pair["problems"].append("air_hit_end")
            if len(air["jump_offset"]) != 1:
                pair["problems"].append("missing_offset")
            elif (short["jump_offset"] != air["jump_offset"] or
                  abs(land["duration"]-short["duration"]-air["jump_offset"][0]) > EPS):
                pair["problems"].append("offset_mismatch")
            elif air["contacts"] and len(air["air_hit_end"]) == 1:
                short_name = (p.parent/f"STB_JumpAttackLand{move}Short.hkx").as_posix()
                earliest = max(air["jump_offset"][0], air["air_hit_end"][0])
                seam = landing_seam(Clip(paths[name].read_bytes()), Clip(paths[short_name].read_bytes()),
                                    cal, air["right"], earliest)
                pair.update(short=short_name, seam=seam)
                if seam["angle"] > 1 or seam["translation"] > .5 or len(set(seam["tracks"])) != 1:
                    if "landing_seam" not in short["warnings"]:
                        short["warnings"].append("landing_seam")
        checked.append(pair)
    return checked


def scan(mo, profile, kit, jobs, rate, stb_models=False):
    roots = sources(mo, profile)
    folder = mo/"mods/Elden Combat"
    if folder not in roots:
        raise ValueError("Elden Combat is not enabled")
    providers = roots[:roots.index(folder)+1]
    if stb_models:
        os.environ.update(STB_GAME=str(mo.parent), STB_MO2=str(mo), STB_PROFILE=profile)
    cal = calibrate(mo, roots, kit, stb_models)
    inputs, groups, others, manifest_diff = {}, defaultdict(list), [], []
    paths = {}
    configs = {}
    manifest = {s.split("  ", 1)[1]: s.split("  ", 1)[0] for s in
                (ROOT/"SHA256SUMS").read_text(encoding="utf-8").splitlines()}
    for local in sorted((folder/ANIM).rglob("config.json")):
        rel = local.relative_to(folder)
        file = winner(providers, rel)
        raw = file.read_bytes()
        digest = sha256(raw).hexdigest()
        config = json.loads(raw)
        configs[rel.as_posix()] = [config.get("priority"), digest, file.relative_to(mo).as_posix()]
        if manifest.get("mods/Elden Combat/"+rel.as_posix()) != digest:
            manifest_diff.append(rel.as_posix())
    for local in files(folder):
        rel = local.relative_to(folder)
        file = winner(providers, rel)
        raw = file.read_bytes()
        digest = sha256(raw).hexdigest()
        inputs[rel.as_posix()] = [file.relative_to(mo).parts[1] if file.is_relative_to(mo/"mods") else "overwrite", digest]
        if manifest.get("mods/Elden Combat/"+rel.as_posix()) != digest:
            manifest_diff.append(rel.as_posix())
        if rel.is_relative_to(ANIM):
            path = rel.relative_to(ANIM)
            paths[path.as_posix()] = file
            try:
                gear = equipment(path)
            except (ValueError, StopIteration, IndexError):
                gear = ("unsupported", path.as_posix())
            groups[digest, classify(path), gear].append((file, path, digest))
        else:
            pack = Pack(raw)
            others.append(dict(path=rel.as_posix(), objects=sum(map(len, pack.objects.values())),
                               is_clip=any(o.startswith("hka") and o.endswith("Animation") for o in pack.objects)))
    for key in manifest:
        path = key.removeprefix("mods/Elden Combat/")
        if path == key:
            continue
        if path.lower().endswith(".hkx") and path not in inputs:
            manifest_diff.append(path)
        if path.startswith(ANIM.as_posix()+"/") and path.endswith("/config.json") and path not in configs:
            manifest_diff.append(path)
    print(f"{len(inputs)} HKX, {len(groups)} distinct clip/profile combinations, {jobs} workers", flush=True)
    rows = []
    work = [g[0] for g in groups.values()]
    with ProcessPoolExecutor(jobs, initializer=init, initargs=(cal, rate)) as pool:
        for i, (group, row) in enumerate(zip(groups.values(), pool.map(measure, work, chunksize=8))):
            row.update(sha256=group[0][2], paths=[p.as_posix() for f, p, digest in group])
            rows.append(row)
            if (i+1) % 500 == 0:
                print(i+1, "checked", flush=True)
    return dict(profile=profile, rate=rate, manifest_diff=manifest_diff, inputs=inputs, configs=configs, calibration=cal,
                non_clips=others, jumps=jump_check(rows, paths, cal), rows=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mo2", type=Path, default=ROOT.parents[1]/"[STB] Mod Organizer")
    parser.add_argument("--profile", default="STB")
    parser.add_argument("--kit", type=Path, default=ROOT.parent/"stb-claude-kit/game/.claude/tools")
    parser.add_argument("--out", type=Path, required=True, help="new report directory outside game assets")
    parser.add_argument("--jobs", type=int, default=4, choices=range(1, 17))
    parser.add_argument("--rate", type=int, default=120, choices=(60, 120, 240))
    parser.add_argument("--stb-models", action="store_true", help="also test all STB longswords and tantos from WEAP")
    args = parser.parse_args()
    mo, out = args.mo2.resolve(), args.out.resolve()
    if any(out.is_relative_to(p.resolve()) for p in (mo, ROOT/"mods", mo.parent/"Data")):
        parser.error("keep reports outside MO2, Data and mods")
    out.mkdir(parents=True, exist_ok=False)
    report = scan(mo, args.profile, args.kit, args.jobs, args.rate, args.stb_models)
    with (out/"audit.json").open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    rows = report["rows"]
    print(Counter(r["kind"] for r in rows for _ in r["paths"]))
    print("errors", Counter(e for r in rows for e in r["errors"] for _ in r["paths"]))
    print("warnings", Counter(e for r in rows for e in r["warnings"] for _ in r["paths"]))
    print("contacts", Counter(h["result"] for r in rows for h in r["contacts"] for _ in r["paths"]))
    print("jump phase pairs", len(report["jumps"]), "differences", sum(bool(j["problems"]) for j in report["jumps"]))
    print("manifest differences", len(report["manifest_diff"]))
    if any(r["errors"] for r in rows) or any(j["problems"] for j in report["jumps"]):
        sys.exit(1)


if __name__ == "__main__":
    main()
