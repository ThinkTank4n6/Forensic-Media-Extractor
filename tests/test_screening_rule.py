"""The skin-tone rule takes in every tone of the Monk scale, and faces are
found with the bundled YuNet (v2026.12.348).

The old rule -- a YCbCr band and "red above 95" -- took in five of the ten
tones of the Monk Skin Tone scale (MST 4 to 8). The darkest two and the
lightest three scored as no skin at all, so a backlog ordered by it put
pictures of people with those skin tones at the back. The rule is now on
hue, saturation and brightness.

Checked here, on the scale's published swatches:
  * all ten tones are in the band, at the swatch's own brightness;
  * a darker exposure (x0.7) of every tone but the darkest is still in it;
  * colors that are plainly not skin (sky, grass, gray, a saturated red or
    orange, black, white) are not -- while sand, wood, beige and tan are,
    as the module says they are: it is a color rule;
  * the NumPy rule and the one-pixel rule agree;
  * a picture's proportion is the share of its pixels in the band;
  * the old rule is shown to miss the five tones, so this test fails if it
    comes back;
  * a face count uses YuNet when the bundled model is there.
"""
import _sandbox  # noqa: F401 -- program state goes to a temp folder
import os
import shutil
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import numpy as np  # noqa: E402

from fme.engines import screening  # noqa: E402

ok = True

# The Monk Skin Tone scale's ten swatches (Ellis Monk, 2019; Google, 2022).
MONK = ["f6ede4", "f3e7db", "f7ead0", "eadaba", "d7bd96",
        "a07e56", "825c43", "604134", "3a312a", "292420"]
NOT_SKIN = {"sky": "87ceeb", "grass": "228b22", "gray": "808080", "red": "e03030",
            "orange": "ff8c00", "black": "101010", "white": "f5f5f5",
            "navy": "000080", "brick red": "cb4154"}
SKIN_COLORED = {"sand": "c2b280", "wood": "8b5a2b", "beige": "e8dcc8", "tan": "d2b48c"}


def check(label, good, detail=""):
    global ok
    ok &= bool(good)
    print(f"  {label}{(': ' + str(detail)) if detail != '' else ''} -- "
          f"{'ok' if good else 'WRONG'}")


def rgb(hexa):
    return [int(hexa[i:i + 2], 16) for i in (0, 2, 4)]


def in_band(colour, factor=1.0):
    pixel = np.clip(np.array([rgb(colour)], dtype=np.float32) * factor, 0, 255)
    return bool(screening.skin_mask(pixel)[0])


def old_rule(r, g, b):
    cb = 128 - 0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 128 + 0.5 * r - 0.418688 * g - 0.081312 * b
    return (77 <= cb <= 127 and 133 <= cr <= 173 and r > 95 and g > 40 and b > 20
            and r > g and r > b and abs(r - g) > 15 and max(r, g, b) - min(r, g, b) > 15)


def main():
    print("Monk scale:")
    every = [in_band(c) for c in MONK]
    check("all ten tones are in the band", all(every), every)
    darker = [in_band(c, 0.7) for c in MONK[:-1]]
    check("a darker exposure of MST 1-9 too", all(darker), darker)
    old = [old_rule(*rgb(c)) for c in MONK]
    check("the old rule missed five of them (what this fixes)",
          old.count(False) == 5 and not any(old[i] for i in (0, 1, 2, 8, 9)), old)
    print("Not skin:")
    wrong = [name for name, c in NOT_SKIN.items() if in_band(c)]
    check("none of the plainly-not-skin colors", not wrong, wrong)
    colored = [name for name, c in SKIN_COLORED.items() if in_band(c)]
    check("sand, wood, beige and tan are in it, as documented: a color rule",
          len(colored) == len(SKIN_COLORED), colored)
    print("Agreement:")
    rng = np.random.default_rng(348)
    sample = rng.integers(0, 256, size=(5000, 3)).astype(np.float32)
    fast = screening.skin_mask(sample)
    slow = np.array([screening._is_skin(p) for p in sample])
    check("NumPy and one-pixel rules agree", bool((fast == slow).all()),
          int((fast != slow).sum()))
    print("A picture:")
    from PIL import Image
    root = tempfile.mkdtemp(prefix="fme_screen_rule-")
    try:
        picture = np.zeros((100, 100, 3), dtype=np.uint8)
        picture[:, :] = rgb(NOT_SKIN["sky"])
        picture[:, :30] = rgb(MONK[9])          # 30% the darkest tone
        picture[:, 30:40] = rgb(MONK[0])        # 10% the lightest
        path = os.path.join(root, "p.png")
        Image.fromarray(picture).save(path)
        got = screening.skin_proportion(path)
        check("proportion of the darkest and lightest tones counted", abs(got - 0.4) < 0.03, got)
        result = screening.score(path, faces=False)
        check("a score says which rule made it", result.get("rule") == screening.RULE, result)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print("Faces:")
    from fme.engines import models
    path, _why = models.check("face_detector")
    try:
        import cv2
        yunet = bool(path) and hasattr(cv2, "FaceDetectorYN_create")
    except ImportError:
        yunet = False
    if yunet:
        check("the bundled YuNet is the face detector", screening._yunet() is not None)
    else:
        print("  YuNet is not usable here; the cascade is the fallback -- not checked")
    print("\nALL OK" if ok else "\nSOMETHING WRONG")
    return 0 if ok else 1


def test_screening_rule():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
