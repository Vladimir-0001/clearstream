"""Tiny, invented pixel patterns only. Run with python3 -m unittest tests.test_subtitle_probe."""

import unittest

try:
    from scripts.sandbox.subtitle_probe import HEIGHT, MAX_FRAMES, WIDTH, probe
except ImportError:  # public export: private test tooling, see private_only.txt
    HEIGHT = MAX_FRAMES = WIDTH = probe = None

# Square, stacked strokes and connected strokes with dots. No fonts or word list.
BOX = ("#####", "#.#.#", "#####", "#.#.#", "#####", "..#..", ".###.")
FORK = ("..#..", "#####", "..#..", ".###.", "#.#.#", "..#..", "..#..")
JOIN = (".#..#.", "......", "....#.", "#...#.", "######", "..#...", ".#....")
A = (BOX, FORK) * 4
B = (JOIN,) * 7


def picture(scene, glyphs=(), *, top=57, shift=0, stacked=False, ink=235):
    # A translating striped backdrop with broad, low-contrast edges.
    row = bytes(32 + 64 * ((x // 16 + scene) % 2) for x in range(WIDTH))
    pixels = bytearray(row * HEIGHT)
    width = sum(len(g[0]) + 1 for g in glyphs)
    for y in (top - 14, top) if stacked else (top,):
        left = (WIDTH - width) // 2 + shift
        for glyph in glyphs:
            for dy, line in enumerate(glyph):
                for dx, mark in enumerate(line):
                    if mark == "#":
                        pixels[(y + dy) * WIDTH + left + dx] = ink
            left += len(glyph[0]) + 1
    return bytes(pixels)


def sample(*lines, **options):
    return [picture(i, line, **options) for i, line in enumerate(lines)]


class SubtitleProbeTests(unittest.TestCase):
    def test_two_different_stable_lines_over_changing_scenes(self):
        self.assertEqual(probe(sample(A, A, (), B, B), overlays_off=True), "subtitle_hint")

    def test_adjacent_cues_with_brightness_variation(self):
        frames = [picture(i, line, ink=210 + i * 5) for i, line in enumerate((B, B, A, A))]
        self.assertEqual(probe(frames, overlays_off=True), "subtitle_hint")

    def test_no_text_and_corner_logo(self):
        self.assertEqual(probe(sample((), (), (), ()), overlays_off=True), "no_pattern")
        logo = sample(*[(BOX, FORK)] * 4, top=60, shift=50)
        self.assertEqual(probe(logo, overlays_off=True), "no_pattern")

    def test_high_contrast_fence_patterns(self):
        narrow = (("#..",) * 7,) * 12
        wide = (("#....",) * 7,) * 8
        self.assertEqual(probe(sample(narrow, narrow, wide, wide), overlays_off=True), "no_pattern")

    def test_one_changed_stroke_pixel_does_not_break_a_pair(self):
        frames = sample(A, A, B, B)
        pixels = bytearray(frames[1])
        pixels[pixels.index(235)] = 32
        frames[1] = bytes(pixels)
        self.assertEqual(probe(frames, overlays_off=True), "subtitle_hint")

    def test_reappearing_static_logo_is_only_one_shape(self):
        self.assertEqual(probe(sample(A, A, (), A, A), overlays_off=True), "uncertain")

    def test_sign_moves_between_two_positions(self):
        frames = sample(A, A, shift=-7) + sample(A, A, shift=7)
        self.assertEqual(probe(frames, overlays_off=True), "uncertain")

    def test_scene_text_changes_at_cuts_only(self):
        frames = [picture(0, A)] * 2 + [picture(1, B)] * 2
        self.assertEqual(probe(frames, overlays_off=True), "uncertain")

    def test_changing_stacked_credits_and_scrolling_text(self):
        credits = sample(A, A, B, B, stacked=True)
        self.assertEqual(probe(credits, overlays_off=True), "no_pattern")
        rolling = [picture(i, line, top=63 - 3 * i) for i, line in enumerate((A, A, B, B))]
        self.assertEqual(probe(rolling, overlays_off=True), "uncertain")

    def test_single_line_credit_cards_can_mimic_subtitles(self):
        # Known false positive when credit cards have the same layout and timing.
        cards = sample(B, B, (), (), A, A, top=51)
        self.assertEqual(probe(cards, overlays_off=True), "subtitle_hint")

    def test_dim_subtitles_can_be_missed(self):
        dim = sample(A, A, B, B, ink=130)
        self.assertEqual(probe(dim, overlays_off=True), "no_pattern")

    def test_soft_subtitles_and_unknown_composition_are_excluded(self):
        rendered = sample(A, A, B, B)
        self.assertEqual(probe(rendered), "uncertain")
        self.assertEqual(probe(rendered, overlays_off=False), "uncertain")
        raw = sample((), (), (), ())
        self.assertEqual(probe(raw, overlays_off=True), "no_pattern")

    def test_caption_changes_alone_do_not_count_as_scene_changes(self):
        frames = [picture(0, line) for line in (A, A, B, B)]
        self.assertEqual(probe(frames, overlays_off=True), "uncertain")

    def test_flashes_and_short_samples(self):
        self.assertEqual(probe(sample(A, B, A, B), overlays_off=True), "uncertain")
        self.assertEqual(probe(sample((), (), ()), overlays_off=True), "uncertain")
        self.assertEqual(probe([], overlays_off=True), "uncertain")

    def test_bounded_input(self):
        def stream():
            for i in range(MAX_FRAMES):
                yield picture(i)
            self.fail("read past the sample budget")

        self.assertEqual(probe(stream(), overlays_off=True), "no_pattern")
        with self.assertRaisesRegex(ValueError, "luma plane"):
            probe([b"short"], overlays_off=True)
