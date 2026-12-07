from fractions import Fraction
from pathlib import Path
import sys
import tempfile
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mix_chart import ALPHABET, MixError, compose, parse_chart


class MixChartTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "out" / "mix.bms"

    def chart(self, mode, rows, headers="", timing=""):
        folder = self.root / str(mode)
        folder.mkdir(exist_ok=True)
        path = folder / "sound.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 44100, 0, "NONE", "not compressed"))
            audio.writeframes(mode.to_bytes(2, "little") * 100)
        chart = folder / "chart.bme"
        chart.write_text(
            "#TITLE テスト\n#PLAYER {}\n#BPM 120\n#WAV01 sound.wav\n#WAV02 sound.wav\n{}\n{}\n{}\n".format(
                1 if mode == 7 else 3, headers, timing, rows
            ),
            encoding="cp932",
        )
        return chart

    def test_music_grace_and_fixed_boundaries(self):
        sp = self.chart(7, "#00118:01\n#00101:02\n#00211:01\n#00311:01\n#00511:02\n#00611:0001\n#00711:01",
                        timing="#00102:0.5\n#00103:F0\n#STOP01 192\n#00209:01")
        dp = self.chart(14, "#00128:01\n#00221:01\n#00321:01\n#00301:02\n#00428:0101\n#00521:01\n#00621:01\n#00721:01",
                        timing="#00102:0.5\n#BPMZZ 240\n#00108:ZZ\n#STOPAB 192\n#00209:AB")
        result = compose(sp, dp, self.output, [3, 5], start=7, grace=1)
        self.assertEqual(result.switch_times_ms, (4500, 6500))
        self.assertEqual(result.grace_end_times_ms, (5500, 7500))
        chart = parse_chart(result.output_path, 14)
        data = {(event.measure, event.channel, event.value) for event in chart.data}
        self.assertNotIn('#00048:', result.output_path.read_text(encoding="utf-8-sig"))
        self.assertIn((1, "18", 1), data)
        self.assertIn((3, "01", 3), data)
        self.assertIn((3, "01", 4), data)
        self.assertIn((4, "28", 3), data)
        self.assertIn((4, "01", 3), data)
        self.assertIn((5, "01", 2), data)
        self.assertIn((6, "11", 1), data)
        self.assertFalse(any(measure in {3, 5} and channel[0] in "1256" for measure, channel, _ in data))
        reused_sp = result.output_path.parent / chart.wav[1]
        reused_dp = result.output_path.parent / chart.wav[3]
        self.assertNotEqual(reused_sp.read_bytes(), reused_dp.read_bytes())

    def test_crossing_holds_become_bgm_and_complete_holds_remain(self):
        sp = self.chart(7, "#00118:01\n#00151:01\n#00351:02\n#00411:01\n#00711:01")
        dp = self.chart(14, "#00128:01\n#00221:01\n#00421:ZZ\n#00521:01ZZ\n#00728:01",
                        headers="#LNOBJ ZZ")
        result = compose(sp, dp, self.output, [3], grace=1)
        chart = parse_chart(result.output_path, 14)
        self.assertEqual([(int(start.position), int(end.position)) for start, end in chart.holds.items()], [(5, 5)])
        self.assertIn((1, "01"), {(event.measure, event.channel) for event in chart.data})
        self.assertFalse(any(event.channel == "51" for event in chart.data))

    def test_half_measure_grace_uses_chart_timing_and_preserves_read_in(self):
        timing = "#00302:0.5\n#00303:00F00000\n#STOP01 96\n#00309:00010000"
        sp = self.chart(7, "#00118:01\n#00511:01", timing=timing)
        dp = self.chart(14, "#00128:01\n#00321:01010101\n#00421:01010000\n#00521:01", timing=timing)

        result = compose(sp, dp, self.output, [3], grace=0.5)

        self.assertEqual(result.switch_times_ms, (6000,))
        self.assertEqual(result.grace_end_times_ms, (6875,))
        chart = parse_chart(result.output_path, 14)
        self.assertEqual([event.position for event in chart.data if event.channel == "21"],
                         [Fraction(17, 4), Fraction(5)])
        self.assertEqual(sorted(event.position for event in chart.data if event.channel == "01"),
                         [Fraction(3), Fraction(13, 4), Fraction(7, 2), Fraction(15, 4), Fraction(4)])

    def test_start_dp_and_force_mode_when_all_right_side_notes_are_removed(self):
        sp = self.chart(7, "#00118:01\n#00511:0001")
        dp = self.chart(14, "#00111:01\n#00328:01\n#00428:01")
        result = compose(sp, dp, self.output, [3], start=14, grace=2)
        data = result.output_path.read_text(encoding="utf-8-sig")
        self.assertIn("#00048:", data)
        self.assertIn("#00111:", data)
        self.assertIn("#00511:", data)
        self.assertNotIn("28:", data)

    def test_rejects_timing_conflicts_and_random(self):
        sp = self.chart(7, "#00118:01\n#00511:01")
        dp = self.chart(14, "#00128:01\n#00521:01", timing="#00302:0.5")
        with self.assertRaisesRegex(MixError, "measure length differs at 003"):
            compose(sp, dp, self.output, [3])
        dp = self.chart(14, "#00128:01\n#00521:01", headers="#RANDOM 2")
        with self.assertRaisesRegex(MixError, "unsupported directive #RANDOM"):
            compose(sp, dp, self.output, [3])
        self.assertFalse(self.output.exists())

    def test_preserves_shared_sample_gain_and_rejects_mismatched_gain(self):
        sp = self.chart(7, "#00118:01\n#00511:01", headers="#VOLWAV 75")
        dp = self.chart(14, "#00128:01\n#00521:01", headers="#VOLWAV 75")
        result = compose(sp, dp, self.output, [3], grace=1)
        self.assertEqual(parse_chart(result.output_path, 14).volwav, 75)
        dp = self.chart(14, "#00128:01\n#00521:01", headers="#VOLWAV 90")
        with self.assertRaisesRegex(MixError, "#VOLWAV differs"):
            compose(sp, dp, self.output, [3], grace=1)

    def test_shares_matching_wav_ids_across_modes_at_the_base36_limit(self):
        tokens = [ALPHABET[key // 36] + ALPHABET[key % 36] for key in range(1, 36 ** 2)]
        definitions = "\n".join(f"#WAV{token} sound.wav" for token in tokens)
        row = "".join(tokens)
        sp = self.chart(7, f"#00118:01\n#00101:{row}\n#00511:02", headers=definitions)
        dp = self.root / "7" / "double.bme"
        dp.write_text(
            f"#PLAYER 3\n#BPM 120\n{definitions}\n#00128:01\n#00301:{row}\n#00528:02\n",
            encoding="ascii",
        )

        result = compose(sp, dp, self.output, [3], grace=1)

        self.assertNotIn("#BASE 62", result.output_path.read_text(encoding="utf-8-sig"))
        mixed = parse_chart(result.output_path, 14)
        self.assertEqual(len(mixed.wav), len(tokens))
        self.assertEqual(len(set(mixed.wav.values())), 1)
        bgm_ids = set(range(1, len(tokens) + 1))
        for measure in (1, 3):
            self.assertEqual(
                {event.value for event in mixed.data if event.measure == measure and event.channel == "01"},
                bgm_ids,
            )


if __name__ == "__main__":
    unittest.main()
