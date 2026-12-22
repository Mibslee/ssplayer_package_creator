import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_analysis import (choose_compression_bitrate, compression_bitrate, compression_gain,
                            efficient_video, reviewed_compression_picture, video_quality_samples)
from video_study import candidate


class VideoCompressionTests(unittest.TestCase):
    def test_similarity_uses_corresponding_presentation_frames_not_arbitrary_seconds(self):
        media = {"format": {"start_time": "0"}, "streams": [{"index": 0, "codec_type": "video"}]}
        source_clock = [0.04 * index for index in range(250)]
        encoded_clock = [time + .0004 for time in source_clock]
        with (patch("media_analysis.probe", return_value=(10, media)),
              patch("media_analysis.picture_stream", return_value={"index": 0}),
              patch("media_analysis.video_timestamps", side_effect=[source_clock, encoded_clock]),
              patch("media_analysis.video_quality_window", return_value=.98) as measure):
            self.assertEqual(video_quality_samples(Path("source.mp4"), Path("output.mp4"), 10, 720, 480), [.98] * 3)
        self.assertEqual([round(call.args[2], 4) for call in measure.call_args_list], [0.96, 4.0, 6.72])
        self.assertEqual([round(call.args[3], 4) for call in measure.call_args_list], [0.9604, 4.0004, 6.7204])

    def test_picture_budget_and_actual_savings(self):
        source = {"pictureBitrateKbps": 1500, "bitrateKbps": 1704, "bytes": 1000}
        self.assertEqual(compression_bitrate(source), 1200)
        self.assertEqual(compression_bitrate(source, ceiling=950), 950)
        self.assertEqual(compression_gain(source, {"bytes": 800}),
                         {"savedBytes": 200, "sizeReductionPercent": 20.0})
        for size in (1000, 1700):
            with self.assertRaisesRegex(ValueError, "未节省体积"):
                compression_gain(source, {"bytes": size})
        self.assertEqual(candidate("720:1200"), (720, 1200))

    def test_default_selects_a_measured_average_bitrate_and_rejects_growth(self):
        original = {"codec": "h264", "codecTag": "avc1", "width": 1280, "height": 720,
                    "bytes": 1000, "duration": 10, "bitrateKbps": 1704, "pictureBitrateKbps": 1500}
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "output.mp4"
            source.write_bytes(b"source")
            output.write_bytes(b"expanded")
            with (patch("media_analysis.video_info", return_value=original),
                  patch("media_analysis.choose_compression_bitrate", return_value=1200) as choose,
                  patch("media_analysis.optimize_video", return_value=(output, {**original, "bytes": 1500})) as encode,
                  patch("media_analysis.video_quality_samples") as quality):
                with self.assertRaisesRegex(ValueError, "未节省体积"):
                    efficient_video(source, output, None, None, "hevc")
                choose.assert_called_once_with(source, original, None, "hevc", .96)
                encode.assert_called_once_with(source, output, None, 1200, "hevc")
                quality.assert_not_called()
                self.assertFalse(output.exists())
            with (patch("media_analysis.video_info", return_value={**original, "codec": "hevc", "codecTag": "hvc1"}),
                  patch("media_analysis.optimize_video") as encode):
                selected, metadata = efficient_video(source, output, None, None, "hevc")
                self.assertEqual(selected, source)
                self.assertEqual(metadata["savedBytes"], 0)
                encode.assert_not_called()

    def test_short_samples_select_a_rate_and_offer_a_review_if_quality_conflicts(self):
        original = {"pictureBitrateKbps": 1500, "bitrateKbps": 1704}
        with patch("media_analysis.sample_video_compression",
                   side_effect=[{"minimumSSIM": .93}, {"minimumSSIM": .965}]) as study:
            self.assertEqual(choose_compression_bitrate(Path("source.mp4"), original, 720, "hevc", .96), 1350)
            self.assertEqual([call.args[3] for call in study.call_args_list], [1200, 1350])
        with patch("media_analysis.sample_video_compression", return_value={"minimumSSIM": .89}):
            with self.assertRaisesRegex(ValueError, "video-study"):
                choose_compression_bitrate(Path("source.mp4"), original, 720, "hevc", .96)

    def test_reviewed_visual_decision_is_bound_to_complete_actual_encode(self):
        source = {"sha256": "a" * 64}
        encoded = {"sha256": "b" * 64}
        review = {"approved": True, "sourceSHA256": source["sha256"], "encodedSHA256": encoded["sha256"],
                  "reason": "The coach remains readable in the actual compact encode.",
                  "observations": [{"sourceSecond": t, "movement": "Foot placement and barbell are clear.",
                                    "overlays": "Timer is legible."} for t in (10, 50, 90)]}
        self.assertEqual(reviewed_compression_picture(review, source, encoded, 100), review)
        with self.assertRaises(ValueError):
            reviewed_compression_picture(review, source, {"sha256": "c" * 64}, 100)
        with self.assertRaises(ValueError):
            reviewed_compression_picture({**review, "observations": review["observations"][:2]}, source, encoded, 100)


if __name__ == "__main__":
    unittest.main()
