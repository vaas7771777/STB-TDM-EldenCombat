"""Create an optional, local MO2 overlay for two known STB 3.2.12 inputs.

Nothing is installed automatically. A changed input is a reason to check the
new release, never to silently reapply the previous release's patch.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

EMPTY = b'<hkparam name="relativeToEndOfClip"></hkparam>'
FALSE = EMPTY.replace(b"></", b">false</")
DODGE = Path("Nemesis_Engine/mod/tudm")
FALMER = Path("Nemesis_Engine/mod/ultcr/falmerbehavior/#0099.txt")
DODGE_HASH = "686e4c71f58bbf16edb92768eb5f2268fdc19767e65f95d8aa3da1f08195c355"
FALMER_HASH = "10aba0eb3792b3aed44a2a5e255353bab9b77487b151f44031658589c7bd48ba"


def changes(mods):
    source = mods / "STB Anim" / DODGE
    creature = mods / "Nemesis Creatures BEHAVIOUR compatibility" / FALMER
    if not source.is_dir() or not creature.is_file():
        raise ValueError("Missing STB 3.2.12 source mods")
    inputs = {p.relative_to(source).as_posix(): data for p in source.rglob("*.txt")
              if EMPTY in (data := p.read_bytes())}
    hashes = sorted((name, sha256(data).hexdigest()) for name, data in inputs.items())
    if sha256(json.dumps(hashes).encode()).hexdigest() != DODGE_HASH:
        raise ValueError("Dodge inputs differ from STB 3.2.12. Check Pandora without this overlay.")
    raw = creature.read_bytes()
    if sha256(raw).hexdigest() != FALMER_HASH:
        raise ValueError("Creature patch differs from STB 3.2.12. Check Pandora without this overlay.")
    # Pandora expects a one-to-one replacement. Split 9 -> 3 into a
    # replacement of three strings and the removal of the other six. This
    # keeps the event name count aligned with the stock #0101 eventInfos.
    pos = raw.index(b"<hkcstring>MRh_SpellFireForgetAimStart</hkcstring>", raw.index(b"2_pairedStop"))
    pos = raw.rindex(b"\n", 0, pos) + 1
    split = b"<!-- CLOSE -->\r\n<!-- MOD_CODE ~ultcr~ OPEN -->\r\n<!-- ORIGINAL -->\r\n"
    result = {DODGE / name: data.replace(EMPTY, FALSE) for name, data in inputs.items()}
    result[FALMER] = raw[:pos] + split + raw[pos:]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mods", type=Path, help="MO2 mods directory")
    parser.add_argument("output", type=Path, help="New ZIP file, outside the installed mods")
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.mods.resolve()) or args.output.suffix.lower() != ".zip":
        parser.error("Choose a new ZIP outside the mods directory")
    try:
        files = changes(args.mods)
        with ZipFile(args.output, "x", ZIP_DEFLATED) as archive:
            for name, data in sorted(files.items()):
                archive.writestr(name.as_posix(), data)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"Wrote {len(files)} overrides. Use only with the verified 3.2.12 inputs.")
