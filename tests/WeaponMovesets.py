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
# A hand is (weapon type, keyword). Bare IDs belong to STB_EldenDLC.esp.
SWORD, DAGGER, EMPTY = (1, None), (2, None), (0, None)
LONG, TANTO, TEST_BLADE = (1, "809"), (2, "804"), (1, "804")
AXE, MACE, SHIELD = (3, None), (4, None), (11, None)
PRESETS = {}


def matches(rule, hands, values, player=True):
    if rule.get("negated"):
        return not matches({**rule, "negated": False}, hands, values, player)
    kind = rule["condition"]
    if kind == "OR":
        return any(matches(c, hands, values, player) for c in rule["Conditions"])
    if kind == "AND":
        return all(matches(c, hands, values, player) for c in rule["Conditions"])
    if kind == "PRESET":
        return all(matches(c, hands, values, player) for c in PRESETS[rule["Preset"]])
    if kind == "IsActorBase":
        return player and rule["Actor base"] == {"pluginName": "Skyrim.esm", "formID": "7"}
    if kind == "CompareValues":
        assert rule["Comparison"] == "=="
        return values[rule["Value A"]["form"]["formID"]] == rule["Value B"]["value"]
    hand = hands[rule["Left hand"]]
    weapon, keyword = hand[:2]
    if kind == "IsEquippedType":
        return weapon == rule["Type"]["value"]
    if kind == "IsEquippedHasKeyword":
        plugin, form = keyword if isinstance(keyword, tuple) else ("STB_EldenDLC.esp", keyword)
        return rule["Keyword"]["form"] == {"pluginName": plugin, "formID": form}
    assert kind == "IsEquipped"
    return len(hand) == 3 and rule["Form"] == {"pluginName": "STB.esp", "formID": hand[2]}


def check():
    root = OAR / "STB Elden Combat"
    PRESETS.clear()
    for preset in json.loads((root / "config.json").read_bytes())["conditionPresets"]:
        PRESETS[preset["name"]] = preset["conditions"]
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
    # Type 5 uses the same clips and combo clock as the DLC two-handed
    # light greatsword. Special weapons still take their own keyword route.
    moveset = INI["Weapons"]["5"]
    assert moveset == INI["Keywords"]["aaMZ_WeapTypeERLightGreatsword"] == "erdlc_lightgreatsword"
    assert [INI[moveset].getfloat(k) for k in ("Light", "Heavy")] == [5, 2]
    special = {
        ("STB.esp", "19010"): "Kw Katana_2h",
        ("STB.esp", "1900E"): "Kw Katana_2h",
        ("STB.esp", "19012"): "Kw Colossalsword",
        "805": "DLC GreatKatana ",
        "80E": "DLC BackhandBlade2H ",
    }
    prefix = "DLC LightGreatsword "
    actions = {p.name[len(prefix):]: p for p in configs if p.name.startswith(prefix)}
    assert set(actions) == {"Sprint", "Jump", *(f"Light{i}" for i in range(1, 6)),
                            *(f"Heavy{i}{charge}" for i in (1, 2) for charge in ("", " Charge"))}
    assert set().union(*(configs[p][1] for p in actions.values())) == set(configs[root / "Greatsword"][1])
    for action, path in actions.items():
        rules, clips = configs[path]
        values = {**dict.fromkeys(STEPS.values(), 1), "91B": int(action.endswith(" Charge"))}
        if step := re.match(r"(Light|Heavy)(\d+)", action):
            values[STEPS[step[1]]] = int(step[2])
        assert clips and not all(matches(c, ((5, None), EMPTY), values, False) for c in rules)
        for clip in clips:
            for keyword in (None, "806"):
                assert wins(clip, ((5, keyword), EMPTY), values) == path, (action, keyword, clip)
                checked += 1
            for keyword, group in special.items():
                winner = wins(clip, ((5, keyword), EMPTY), values)
                assert winner.name.startswith(group), (action, keyword, clip, winner)
                checked += 1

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
            partner = EMPTY if item == TANTO else ordinary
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
                if item == TANTO and not paired and not left:
                    assert wins(clip, (TANTO, SHIELD), values) == path, (path, clip)
                    checked += 1
    # A mixed loadout should select the same attacks as replacing only
    # the tanto with a regular dagger, preserving the other weapon's set.
    powers = {clip for clip in configs[root / "Dagger"][1]
              if clip.startswith("1hm_attackpower") or "heavy" in clip}
    special = {clip for clip in powers if "sprint" in clip or "heavy" in clip}
    assert len(powers) == 9 and len(special) == 4
    partners = (DAGGER, SWORD, AXE, MACE, LONG)
    mixed = [(TANTO, p) for p in partners] + [(p, TANTO) for p in partners]
    blocked = [*mixed, (TEST_BLADE, TANTO), (TANTO, TEST_BLADE)]
    for kind in (5, 6, 7, 8, 9, 10, 12, 13, 14, 15, 16, 17, 18):
        blocked.extend(((TANTO, (kind, None)), ((kind, None), TANTO)))
    allowed = ((TANTO, EMPTY), (EMPTY, TANTO), (TANTO, SHIELD), (SHIELD, TANTO), (TANTO, TANTO))
    for hands in allowed:
        assert all(matches(c, hands, {}) for c in PRESETS["Tanto loadout"]), hands
    for hands in blocked:
        assert not all(matches(c, hands, {}) for c in PRESETS["Tanto loadout"]), hands

    def ordinary_pair(hands):
        return tuple(DAGGER if hand == TANTO else hand for hand in hands)

    for path, (rules, clips) in configs.items():
        if path.name.startswith("DLC BackhandBlade "):
            for hands in blocked:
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
                    assert wins(clip, hands, values) == wins(clip, ordinary_pair(hands), values), (hands, clip, values)
                    checked += 1
                for hands in ((TANTO, EMPTY), (TANTO, TANTO), (TANTO, SHIELD), (TEST_BLADE, DAGGER)):
                    assert wins(clip, hands, values).name.startswith("DLC BackhandBlade "), (hands, clip)
                    checked += 1
                checked += 1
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
                assert wins(clip, hands, values) == wins(clip, ordinary_pair(hands), values), (hands, clip)
                checked += 1
            checked += 1
    katana = (1, ("STB.esp", "1900E"))
    for step in (1, 2, 3, 4):
        values = {**dict.fromkeys(STEPS.values(), 1), "917": step, "91B": 0}
        assert wins("dw1hm1hm_powerattack.hkx", (katana, katana), values) == root / f"Kw Katana Paired{step}"
        checked += 1
    clubs = [(4, None, fid) for fid in ("16DDB", "16DDF", "17765", "19945")]
    idle_rules, idle_files = configs[root / "Mace Paired Idle"]
    assert idle_files == ["dw1hm1hmidle.hkx"]
    assert INI["mace"].getint("Paired") == 3
    assert INI["waraxe"].getint("Paired") == 4
    assert not any(path.name.startswith("Club Pair") for path in configs)
    for other in (SWORD, DAGGER, SHIELD, EMPTY):
        for hands in ((other, other), (AXE, other), (other, AXE), (other, MACE), (MACE, other)):
            assert not all(matches(c, hands, {}) for c in idle_rules), hands
            checked += 1
    for right in [AXE, MACE, *clubs]:
        for left in [AXE, MACE, *clubs]:
            hands = (right, left)
            assert all(matches(c, hands, {}) for c in idle_rules) == (right[0] == left[0])
            if right[0] == left[0]:
                assert wins("dw1hm1hmidle.hkx", hands, {}) == root / "Mace Paired Idle"
            assert not all(matches(c, hands, {}, False) for c in idle_rules)
            checked += 1
            types = ["Waraxe" if item == AXE else "Mace" for item in hands]
            group = types[0]
            attack, jump = group, group + " Pair Jump"
            if types[0] != types[1]:
                attack, jump = "Pair " + " ".join(types), "Pair Jump " + " ".join(types)
            for step in range(1, 5 if hands == (AXE, AXE) else 4):
                values = {**dict.fromkeys(STEPS.values(), 1), "917": step, "91B": 0}
                for clip, name in (
                    ("dw1hm1hm_powerattack.hkx", f"{attack} Paired{step}"),
                    ("1hmlefthand_attackforwardsprint.hkx", attack + " Paired1"),
                    ("tsw/jumpattacklight.hkx", jump),
                    ("tsw/stb_jumpattacklandlight.hkx", jump),
                    ("tsw/stb_jumpattacklandlightshort.hkx", jump),
                ):
                    winner = wins(clip, hands, values)
                    assert winner == root / name, (hands, clip, step, name, winner)
                    assert not all(matches(c, hands, values, False) for c in configs[winner][0])
                    checked += 1
    print(f"Verified {checked} OAR clip selections including the original test blade.")


if __name__ == "__main__":
    check()
