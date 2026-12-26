"""Check which player attack wins in the shipped OAR folders (Python 3.10+)."""
from collections import defaultdict
from configparser import ConfigParser
import json
from pathlib import Path
import re

MOD = Path(__file__).resolve().parents[1] / "mods/Elden Combat"
OAR = MOD / "meshes/actors/character/animations/OpenAnimationReplacer"
INI = ConfigParser()
INI.read(MOD / "SKSE/Plugins/STB_EldenMovesets.ini", encoding="utf-8-sig")
STEPS = {"Light": "915", "Heavy": "916", "Paired": "917", "Left": "918"}
# A hand is (weapon type, STB_EldenDLC keyword), with no other special keywords.
SWORD, DAGGER, EMPTY = (1, None), (2, None), (0, None)
LONG, TANTO, TEST_BLADE = (1, "809"), (2, "804"), (1, "804")


def matches(rule, hands, values, player=True):
    if rule.get("negated"):
        return not matches({**rule, "negated": False}, hands, values, player)
    kind = rule["condition"]
    if kind == "OR":
        return any(matches(c, hands, values, player) for c in rule["Conditions"])
    if kind == "IsActorBase":
        return player and rule["Actor base"] == {"pluginName": "Skyrim.esm", "formID": "7"}
    if kind == "CompareValues":
        assert rule["Comparison"] == "=="
        return values[rule["Value A"]["form"]["formID"]] == rule["Value B"]["value"]
    weapon, keyword = hands[rule["Left hand"]]
    if kind == "IsEquippedType":
        return weapon == rule["Type"]["value"]
    if kind == "IsEquippedHasKeyword":
        return rule["Keyword"]["form"] == {"pluginName": "STB_EldenDLC.esp", "formID": keyword}
    assert kind == "IsEquipped"
    return False  # None of these fixtures is a curved sword.


def check():
    configs = {}
    candidates = defaultdict(list)
    for folder in ("STB Elden Combat", "STB Universal Retarget - Dual Daggers"):
        for path in (OAR / folder).glob("*/config.json"):
            cfg = json.loads(path.read_bytes())
            clips = [p.relative_to(path.parent).as_posix().lower() for p in path.parent.rglob("*.hkx")]
            configs[path.parent] = (cfg["conditions"], clips)
            for clip in clips:
                candidates[clip].append((cfg["priority"], path.parent))

    def wins(clip, hands, values):
        return max((priority, source) for priority, source in candidates[clip]
                   if all(matches(c, hands, values) for c in configs[source][0]))[1]

    checked = 0
    for name, item, ordinary, key in (
        ("LightGreatsword1H", LONG, SWORD, "aaMZ_WeapTypeERLightGreatsword1H"),
        ("BackhandBlade", TANTO, DAGGER, "aaMZ_WeapTypeERBackhandBlade"),
        ("BackhandBlade", TEST_BLADE, SWORD, "aaMZ_WeapTypeERBackhandBlade"),
    ):
        moveset = INI["Keywords"][key]
        assert moveset == "erdlc_" + name.lower()
        prefix = "DLC " + name + " "
        actions = {p.name[len(prefix):]: p for p in configs if p.name.startswith(prefix)}
        for attack in STEPS:
            for i in range(1, int(INI[moveset].getfloat(attack)) + 1):
                assert attack + str(i) in actions
        for action, path in actions.items():
            rules, clips = configs[path]
            paired = action.startswith(("Pair", "Dual"))
            left = action.startswith("Left")
            partner = SWORD if item == TANTO else ordinary
            hands = (item, item) if paired else (partner, item) if left else (item, EMPTY)
            values = dict.fromkeys(STEPS.values(), 1)
            values["91B"] = int(action.endswith(" Charge"))
            if step := re.search(r"(Light|Left|Paired|Heavy)(\d+)", action):
                values[STEPS[step[1]]] = int(step[2])
            assert clips and not all(matches(c, hands, values, False) for c in rules), path
            for other in ((ordinary, ordinary), (item, ordinary), (ordinary, item)):
                if paired or other[left] != item:
                    assert not all(matches(c, other, values) for c in rules), (path, other)
            for clip in clips:
                winner = wins(clip, hands, values)
                assert winner == path, (hands, clip, path, winner)
                checked += 1
    # Compare both hand orders to two ordinary daggers, including charged
    # steps, all five directions, sprint and both jump landing variants.
    root = OAR / "STB Elden Combat"
    powers = {clip for clip in configs[root / "Dagger"][1]
              if clip.startswith("1hm_attackpower") or "heavy" in clip}
    special = {clip for clip in powers if "sprint" in clip or "heavy" in clip}
    assert len(powers) == 9 and len(special) == 4
    mixed = ((TANTO, DAGGER), (DAGGER, TANTO))
    for path, (rules, clips) in configs.items():
        if path.name.startswith("DLC BackhandBlade "):
            for hands in mixed:
                # The hand predicates alone must reject this loadout for every
                # action, including the shield adjustment, regardless of step.
                assert not all(matches(c, hands, {}) for c in rules if c["condition"] != "CompareValues"), path
                checked += 1
    for step in (1, 2):
        for charge in (0, 1):
            values = {**dict.fromkeys(STEPS.values(), 1), "916": step, "91B": charge}
            for clip in powers:
                plain = wins(clip, (DAGGER, DAGGER), values)
                assert plain.name == ("Dagger" if clip in special or (step == 1 and not charge)
                                      else f"Dagger Heavy{step}" + (" Charge" if charge else ""))
                for hands in mixed:
                    assert wins(clip, hands, values) == plain, (hands, clip, values)
                for hands in ((TANTO, EMPTY), (TANTO, TANTO), (TANTO, SWORD), (TEST_BLADE, DAGGER)):
                    assert wins(clip, hands, values).name.startswith("DLC BackhandBlade "), (hands, clip)
                checked += 7
    # LMB is the dual-wield slot, left sprint slot or paired jump. The graph
    # calls that jump "Light" even though it attacks with both daggers.
    for step in range(1, int(INI["dagger"].getfloat("Paired")) + 1):
        values = {**dict.fromkeys(STEPS.values(), 1), "917": step, "91B": 0}
        for clip, action in (
            ("dw1hm1hm_powerattack.hkx", f"Dagger Paired{step}"),
            ("1hmlefthand_attackforwardsprint.hkx", "Dagger Paired1"),
            ("tsw/jumpattacklight.hkx", "Dagger Pair Jump"),
            ("tsw/stb_jumpattacklandlight.hkx", "Dagger Pair Jump"),
            ("tsw/stb_jumpattacklandlightshort.hkx", "Dagger Pair Jump"),
        ):
            plain = wins(clip, (DAGGER, DAGGER), values)
            assert plain.name == action, (clip, plain)
            for hands in mixed:
                assert wins(clip, hands, values) == plain, (hands, clip)
            checked += 3
    print(f"Verified {checked} OAR clip selections including the original test blade.")


if __name__ == "__main__":
    check()
