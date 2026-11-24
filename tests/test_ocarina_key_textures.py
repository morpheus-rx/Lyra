"""Game-free: the Ocarina note textures use the same key glyphs as the keyboard prompt font.

python -I -B tests/test_ocarina_key_textures.py
"""
import io
import sys
from pathlib import Path

RUN_ALL_MODULES = ["PIL", "fontTools"]
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "nx2"))
import prompt_assets as P  # noqa: E402
import prompt_keys as K  # noqa: E402


def main():
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.tables.DefaultTable import DefaultTable

    # Give two keys the same code points that faces_font assigns in a real build.
    font = TTFont(Path(P.KENNEY_KEYBOARD) / K.FONT)
    keys = (0x45, 0x51)
    cmap = DefaultTable("cmap")
    cmap.data = P.cmap4({K.KEY_BASE + key: font.getGlyphID(K.kenney_name(key)) for key in keys}, set())
    font["cmap"] = cmap
    data = io.BytesIO()
    font.save(data)
    textures = {name: (None, None, 48, 32) for name in P.NOTES}
    layers = P.face_layers(b"", textures, "keyboard", data.getvalue())
    by_note = {(layer.texture, layer.sw, layer.pad): layer.im for layer in layers}
    assert set(by_note) == {(note, P.SW[button], key) for note, button in P.NOTES.items() for key in keys}
    for note, button in P.NOTES.items():
        first, second = (by_note[note, P.SW[button], key] for key in keys)
        assert first.size == second.size == (48, 32)
        assert first.getchannel("A").getbbox() and second.getchannel("A").getbbox()
        assert first.tobytes() != second.tobytes(), f"{note} shows the same image for E and Q"
    print("ok: each Ocarina note has a distinct texture for each available key")


if __name__ == "__main__":
    main()
