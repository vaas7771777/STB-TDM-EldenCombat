"""Profile-specific skeleton, equipment and collision probes for the read-only EC audit."""
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

from hkx_reader import Clip, Pack

ANIM = Path("meshes/actors/character/animations")
OAR = ANIM/"OpenAnimationReplacer/STB Elden Combat"
MESHES = {
    "Dagger": "weapons/iron/IronDagger.nif",
    "Sword": "weapons/steel/SteelSword.nif",
    "Greatsword": "weapons/steel/SteelGreatsword.nif",
    "Kw Katana": "weapons/Katanas/1H_B.nif",
    "Kw Katana_2h": "weapons/steel/steeldaikatana.nif",
    "Kw Curvedsword": "74_w/scimitars/saber_iron.nif",
    "Mace": "weapons/steel/steelmace.nif",
    "Club": "74_w/others/club_iron.nif",
    "Waraxe": "weapons/steel/steelwaraxe.nif",
    "Kw Spear": "weapons/spear of skyrim/iron_spear.nif",
    "Battleaxe": "weapons/steel/SteelBattleaxe.nif",
    "Warhammer": "weapons/dest_draugrwaraxe/dest_draugwarhammer_v2.nif",
    "Kw Colossalsword": "ultra greatswords/iron/claymore.nif",
    "DLC BackhandBlade": "74_w/tantos/tanto_iron.nif",
    "DLC BackhandBlade2H": "STB/ERDLC/TestBackhandBlade.nif",
    "DLC LightGreatsword1H": "74_w/longsword/longsword_iron.nif",
    "DLC GreatKatana": "STB/ERDLC/TestGreatKatana.nif",
}
ALIASES = {"DLC LightGreatsword": "Greatsword", "DLC GreatKatana1H": "Kw Katana",
           "Kw Spear_2h": "Kw Spear"}
CLASSES = sorted([*MESHES, *ALIASES, "Fist"], key=len, reverse=True)
ADJUST = {name: name+" Pair Shield" for name in ("Kw Katana", "Kw Spear", "Kw Curvedsword")}
ADJUST.update({name: name+" Left Attachment"
               for name in ("DLC GreatKatana1H", "DLC LightGreatsword1H", "DLC BackhandBlade")})


def equipment(path):
    """For L/R events the active hand comes from the marker, never the source slot name."""
    if path.parts[0] == "TSW" or "UGS Calibrated" in path.as_posix() or "stb_dodge" in path.name.lower():
        return ("Sword", "Sword") if path.parts[0] == "TSW" else ("", "")
    group = path.parts[2]
    if group == "Pair Jump":
        return "Sword", "Sword"
    if group.startswith("Pair "):
        right, left = group.removeprefix("Pair ").removeprefix("Jump ").split()[:2]
        if right not in CLASSES or left not in CLASSES:
            raise ValueError(group)
        return right, left
    for cls in CLASSES:
        if group == cls or group.startswith(cls+" "):
            return cls, cls
    raise ValueError("unrecognised equipment group: "+group)


def sources(mo, profile):
    text = (mo/"profiles"/profile/"modlist.txt").read_text(encoding="utf-8-sig")
    return [mo/"overwrite"]+[mo/"mods"/s[1:] for s in text.splitlines() if s.startswith("+")]


def winner(roots, rel):
    if rel.is_absolute() or ".." in rel.parts:
        raise ValueError(rel)
    for folder in roots:
        if (folder/rel).is_file():
            return folder/rel
    raise FileNotFoundError(rel)


def mesh_points(file):
    from nif_tex import _av_end, geometry
    from niflib import Nif
    nif = Nif(file)
    root = nif.blocks[nif.roots[0]][1]

    def transform(block, xyz):
        m = struct.unpack_from("<13f", block, _av_end(block)-56)
        return tuple(m[i]+m[12]*sum(m[3+i*3+j]*xyz[j] for j in range(3)) for i in range(3))

    for kind, data in nif.blocks:
        if kind not in ("BSTriShape", "BSSubIndexTriShape", "NiTriShape"):
            continue
        name = nif.strings[struct.unpack_from("<I", data)[0]].lower()
        if "blood" in name or "scabbard" in name or name == "scb":
            continue
        points = []
        geometry(nif.blocks, kind, data, points)
        for p in points:
            point = transform(data, p)
            yield point if data is root else transform(root, point)


def probes(cls, points):
    # Local +Y along the shaft. TestBackhandBlade is already reversed in its NIF.
    flip = -1 if cls == "DLC BackhandBlade" else 1
    sign = -1 if cls.startswith("DLC BackhandBlade") else 1
    oriented = [(x, y*flip*sign, z*flip) for x, y, z in points]
    end = max(y for x, y, z in oriented)
    if not 15 < end < 230:
        raise ValueError(f"{cls}: check drawing axis/scale ({end:g})")
    head = cls in {"Mace", "Club", "Waraxe", "Battleaxe", "Warhammer"}
    start = end*.62 if head else max(6, end*.15)
    # Centre line from cross-sections, including blade curvature. Avoid empty slices
    # (a long straight edge often has no intermediate vertices).
    result = []
    for i in range(9):
        y = start+(end-start)*i/8
        near = [(a, c) for a, b, c in oriented if abs(b-y) <= max(2, (end-start)/16)]
        if not near:
            continue
        x, z = zip(*near)
        result.append(((min(x)+max(x))/2, y*sign, (min(z)+max(z))/2))
    if len(result) < 2:
        raise ValueError(f"insufficient sections for {cls}")
    return result


def add_stb_models(asset):
    """Use the exact weapon lists from the matching EC checkout and winning WEAP records."""
    from buildcache import Build
    build = Build()
    header = (Path(__file__).resolve().parents[1]/"src/EldenCombat/src-elden/STBWeaponSets.h").read_text(
        encoding="utf-8")
    variants = {"DLC LightGreatsword1H": {}, "DLC BackhandBlade": {}, "Dagger": {}, "Club": {}}
    club = OAR/"Club Paired1/config.json"
    rules = json.loads(asset(club).read_bytes())["conditions"]
    for rule in next(r["Conditions"] for r in rules if r["condition"] == "OR"):
        form = rule["Form"]
        weapon = build.record(*build.versions((form["pluginName"].lower(), int(form["formID"], 16)))[-1])
        assert weapon.sig == b"WEAP" and weapon.get(b"DNAM")[0] == 4
        path = Path("meshes")/weapon.get(b"MODL").rstrip(b"\0").decode().replace("\\", "/")
        variants["Club"][weapon.edid()] = probes("Club", mesh_points(asset(path)))
    for array, key in (("longswords", "DLC LightGreatsword1H"), ("tantos", "DLC BackhandBlade")):
        body = header.split(array+"[]{", 1)[1].split("};", 1)[0]
        for form in re.findall(r"0x[0-9a-fA-F]+", re.sub("//[^\n]*", "", body)):
            weapon = build.record(*build.versions(("stb.esp", int(form, 16)))[-1])
            if weapon.sig != b"WEAP":
                raise ValueError(f"{form} is not a weapon")
            model_path = Path("meshes")/weapon.get(b"MODL").rstrip(b"\0").decode().replace("\\", "/")
            points = list(mesh_points(asset(model_path)))
            label = form+" "+weapon.edid()
            variants[key][label] = probes(key, points)
            if array == "tantos":
                variants["Dagger"][label+" (forward)"] = probes("Dagger", points)
    if any(not v for v in variants.values()):
        raise ValueError("missing STB loadout")
    return variants


def calibrate(mo, roots, kit, stb_models=False):
    if not (kit/"niflib.py").is_file() or not (kit/"bsa_tool.py").is_file():
        raise FileNotFoundError(f"Set --kit to STB tools: {kit}")
    sys.path.insert(0, str(kit))
    from bsa_tool import read_files
    provenance = {}

    def asset(rel):
        p = winner(roots, rel)
        provider = p.relative_to(mo).parts[1] if p.is_relative_to(mo/"mods") else "overwrite"
        provenance[rel.as_posix()] = [provider, hashlib.sha256(p.read_bytes()).hexdigest()]
        return p

    skeleton = asset(Path("meshes/actors/character/character assets/skeleton.hkx"))
    names, parents = Pack(skeleton.read_bytes()).skeleton()
    female = asset(Path("meshes/actors/character/character assets female/skeleton_female.hkx"))
    fnames, fparents = Pack(female.read_bytes()).skeleton()
    if names[:99] != fnames[:99] or parents[:99] != fparents[:99]:
        raise ValueError("first 99 male/female tracks differ")
    index = names.index("Shield")
    base = ANIM/"dw_shieldadjustment.hkx"
    try:
        raw = asset(base).read_bytes()
    except FileNotFoundError:
        archive = mo.parent/"Data/Skyrim - Animations.bsa"
        key = base.as_posix().replace("/", "\\")
        raw = read_files(archive, {key})[key]
        provenance[base.as_posix()] = [archive.name, hashlib.sha256(raw).hexdigest()]
    adjust = {"vanilla": Pack(raw).vanilla_shield(index) if b"hkaSplineCompressedAnimation" in raw
              else Clip(raw).local(0, index)}
    for cls, name in ADJUST.items():
        clip = Clip(asset(OAR/name/"DW_ShieldAdjustment.hkx").read_bytes())
        adjust[cls] = clip.local(0, index)
        if any(clip.local(i, index) != adjust[cls] for i in range(1, clip.frames)):
            raise ValueError("expected constant left attachment: "+name)
    model = {}
    for cls, path in MESHES.items():
        model[cls] = probes(cls, mesh_points(asset(Path("meshes")/path)))
    for cls, alias in ALIASES.items():
        model[cls] = model[alias]
    return dict(names=names[:99], parents=parents[:99], adjust=adjust, model=model, sources=provenance,
                variants=add_stb_models(asset) if stb_models else {})
