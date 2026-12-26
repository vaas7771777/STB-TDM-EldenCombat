"""Verify actual Pandora output after export. Python 3.10+ and hkxc convert."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import subprocess
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
RULES = ROOT / "src/Pandora/Transitions.xml"
CHAR = Path("meshes/actors/character")


def field(node, key):
    return node.find(f"hkparam[@name='{key}']")


def text(node, key):
    part = field(node, key)
    return (part.text or "").strip() if part is not None else ""


def only(items):
    result, = items
    return result


class Graph:
    def __init__(self, path, tool):
        with tempfile.TemporaryDirectory() as work:
            dest = Path(work) / "graph.xml"
            subprocess.run([tool, "convert", "--input", path, "--format", "xml",
                            "--output", dest], check=True, capture_output=True)
            data = ET.parse(dest).find("hksection")
        self.nodes = {n.get("name"): n for n in data.findall("hkobject")}
        assert len(self.nodes) == len(data.findall("hkobject"))
        for node in self.nodes.values():
            for p in node.iter("hkparam"):
                for ref in re.findall(r"#\d+", p.text or ""):
                    assert ref in self.nodes, (path, ref)
        if "behaviors" in path.parts:
            strings = self.node("hkbBehaviorGraphStringData")
            graph = self.node("hkbBehaviorGraphData")
            self.events = [s.text for s in field(strings, "eventNames")]
            self.variables = [s.text for s in field(strings, "variableNames")]
            values = self.nodes[text(graph, "variableInitialValues")]
            assert len(self.events) == len(field(graph, "eventInfos"))
            assert len(self.variables) == len(field(graph, "variableInfos")) == len(field(values, "wordVariableValues"))

    def node(self, kind, name=None):
        return only(n for n in self.nodes.values() if n.get("class") == kind
                    and (name is None or text(n, "name") == name))

    def states(self, machine):
        sm = self.node("hkbStateMachine", machine)
        states = [self.nodes[k] for k in text(sm, "states").split()]
        assert len({text(s, "stateId") for s in states}) == len(states), machine
        return {text(s, "name"): s for s in states}

    def transitions(self, state, wildcard=False):
        ref = text(state, "wildcardTransitions" if wildcard else "transitions")
        return field(self.nodes[ref], "transitions")

    def event(self, row, name="eventId"):
        i = int(text(row, name))
        assert -1 <= i < len(self.events)
        return self.events[i] if i >= 0 else "-"

    def condition(self, row):
        ref = text(row, "condition")
        return None if ref == "null" else text(self.nodes[ref], "expression")

    def binding(self, node, key):
        bindings = self.nodes[text(node, "variableBindingSet")]
        b = only(p for p in field(bindings, "bindings") if text(p, "memberPath") == key)
        return self.variables[int(text(b, "variableIndex"))]


def check_jumps(g):
    root = g.node("hkbStateMachine", "RootBehaviorGraph")
    states = g.states("RootBehaviorGraph")
    assert g.variables.count("STB_EldenJumpActive") == 1
    guarded = {"JumpFall", "JumpFallDirectional", "JumpLand", "JumpLandDirectional",
               "JumpLandEnd", "JumpStandingStart", "JumpDirectionalStart"}
    rows = g.transitions(root, True)
    assert guarded <= {g.event(r) for r in rows}
    for r in rows:
        if g.event(r) in guarded:
            assert "STB_EldenJumpActive == 0" in g.condition(r)
    paths = []
    for kind in ("Light", "Heavy"):
        name = "TSW_JumpAttack" + kind
        air = states[name]
        assert text(only(r for r in rows if g.event(r) == name), "toStateId") == text(air, "stateId")
        exits = {g.event(r): text(r, "toStateId") for r in g.transitions(air)}
        assert exits["TSW_JumpAttackEnd"] == text(states["JumpFallState"], "stateId")
        paths.append(text(g.node("hkbClipGenerator", name + "_Clip"), "animationName"))
        for suffix in ("", "Short"):
            target = "STB_JumpAttackLand" + kind + suffix
            state = states[target]
            assert exits[target] == text(state, "stateId")
            end = only(g.transitions(state))
            assert g.event(end) == "TSW_JumpAttackEnd"
            assert text(end, "toStateId") == text(states["Default_State"], "stateId")
            notify = g.nodes[text(state, "exitNotifyEvents")]
            assert [g.event(x, "id") for x in field(notify, "events")] == ["JumpLandEnd", "EnableBumper"]
            paths.append(text(g.node("hkbClipGenerator", target + "_Clip"), "animationName"))
    assert len(set(paths)) == 6 and all((ROOT / "mods/Elden Combat" / CHAR / p.replace("\\", "/")).is_file()
                                       or (ROOT / "mods/Elden Combat" / CHAR / p.replace("\\", "/").replace("Animations/", "animations/")).is_file()
                                       for p in paths)
    return paths


def check_weapon(g):
    attack = g.states("1HM_AttackBehavior")
    assert g.variables.count("STB_EldenPlayerEntry") == g.variables.count("STBTwoHandArmPitch") == 1
    for part in ("ProperCastDirectionLeftArm", "ProperCastDirectionRightArm",
                 "AimingBowAttackLeftArm", "AimingRightArm"):
        assert g.binding(g.node("hkbTwistModifier", part + "TwistModifier"), "twistAngle") == "STBTwoHandArmPitch"
    count = 0
    for group in ET.parse(RULES).getroot():
        lookup = g.states(group.get("machine"))
        actual = list(g.transitions(lookup[group.get("name")]))
        for rule in group.findall("add"):
            def matches(r):
                if g.event(r) != rule.get("event") or text(r, "toStateId") != text(lookup[rule.get("to")], "stateId"):
                    return False
                if g.condition(r) != rule.get("when"):
                    return False
                if text(g.nodes[text(r, "transition")], "name") != rule.get("blend"):
                    return False
                if rule.get("nested") and text(r, "toNestedStateId") != text(attack[rule.get("nested")], "stateId"):
                    return False
                if set(text(r, "flags").replace("FLAG_", "").split("|")) != set(rule.get("flags", "0").split("|")):
                    return False
                for span in ("triggerInterval", "initiateInterval"):
                    bounds = field(r, span)[0]
                    if [g.event(bounds, tag) for tag in ("enterEventId", "exitEventId")] != rule.get(span, "- -").split():
                        return False
                return True
            hits = [i for i, row in enumerate(actual) if matches(row)]
            assert hits, (group.get("name"), rule.attrib)
            actual.pop(hits[0])
            count += 1
        for match in group.findall("match"):
            assert not any(g.event(r) == match.get("event") and
                           text(r, "toStateId") == text(lookup[match.get("to")], "stateId") and
                           g.condition(r) == match.get("when") for r in actual), (group.get("name"), match.attrib)
    assert count == 253
    for base in ("1HM_AttackPower", "2HM_AttackPower", "2HW_AttackPower", "1HM_AttackPowerFwd"):
        sm = g.node("hkbStateMachine", base + "_Behavior")
        states = g.states(base + "_Behavior")
        if base != "1HM_AttackPower":
            assert g.binding(sm, "startStateId") == "iIsPlayer"
        if base.endswith("Fwd"):
            assert float(text(g.nodes[text(states[base + "_Outro"], "generator")], "startTime")) == 0
            assert base + "_Outro_NPC" in states
        else:
            intro = only(r for r in g.transitions(states[base + "_Intro"]) if g.event(r) == "00NextClip")
            assert text(intro, "toStateId") == text(states[base + "_NPC"], "stateId")
    clips = []
    for node in g.nodes.values():
        if node.get("class") != "hkbManualSelectorGenerator" or not text(node, "name").startswith("TSW_"):
            continue
        assert g.binding(node, "selectedGeneratorIndex") == "iIsPlayer"
        normal, player = text(node, "generators").split()
        assert normal != player
        clip = g.nodes[player]
        name = text(clip, "name")
        assert g.binding(clip, "playbackSpeed") == ("leftWeaponSpeedMult" if "LeftHand" in name else "weaponSpeedMult")
        clips.append(name)
    assert len(clips) == 11 and len(set(clips)) == 8
    return set(clips)


def check(output, tool, sentinel):
    log = (output / "STB-EldenCombat-Pandora.log").read_text(encoding="utf-8-sig")
    assert log.startswith("OK STB Elden Combat"), log
    engine = (output / "Engine.log").read_text(encoding="utf-8-sig", errors="replace")
    assert not re.search(r"^(?:ERROR|FATAL)\s*:", engine, re.MULTILINE), "Check Engine.log"
    active = json.loads((output / "Pandora_Engine/ActiveMods.json").read_bytes())
    assert {"stbec", "stbanm"} <= {x["code"] for x in active if x["active"]}
    # A missing graph silently falls back to the old, pre-generated EC file in MO2.
    legacy = ROOT / "mods/Elden Combat"
    expected = [p.relative_to(legacy) for p in (legacy / CHAR).rglob("*")
                if p.suffix.lower() == ".hkx" and "animations" not in p.parts]
    assert expected, "No legacy behavior files found in the repository"
    expected.append(Path("meshes/animationdatasinglefile.txt"))
    for path in expected:
        assert (output / path).is_file() and (output / path).stat().st_size, f"Missing export: {path}"
    root = output / CHAR
    master = Graph(root / "behaviors/0_master.hkx", tool)
    weapon = Graph(root / "behaviors/1hm_behavior.hkx", tool)
    if sentinel:
        for graph in (master, weapon):
            assert "STB_TestInsertedEvent" in graph.events and "STB_TestInsertedVariable" in graph.variables
    paths = check_jumps(master)
    clips = check_weapon(weapon)
    for project in ("characters/defaultmale.hkx", "characters female/defaultfemale.hkx"):
        data = Graph(root / project, tool).node("hkbCharacterStringData")
        names = Counter(n.text for n in field(data, "animationNames"))
        assert all(names[path] == 1 for path in paths)
    lines = (output / "meshes/animationdatasinglefile.txt").read_bytes().decode("latin-1").splitlines()
    for clip in clips:
        def records(name):
            return [lines[i+1:i+6+int(lines[i+5])] for i, item in enumerate(lines) if item == name]
        assert len(records(clip)) == 2 and records(clip) == records(clip.removeprefix("TSW_"))[:2], clip
    print(f"Verified {len(expected)} overrides, 253 EC routes, jump and landing states, power selectors, pitch, 11 sprint selectors and 16 motion entries.")


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("output", type=Path)
    args.add_argument("--hkxc", type=Path, required=True)
    args.add_argument("--sentinel", action="store_true", help="Require additional test event and variable")
    cmd = args.parse_args()
    check(cmd.output, cmd.hkxc, cmd.sentinel)
