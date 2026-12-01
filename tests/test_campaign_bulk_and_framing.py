"""Unit tests for Bulk Campaign Logo/Music, split_fit layout, edge-safe cam_crop,
and Worker batch merge / finalize audio ordering."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.modes import clean_campaign_music, clean_campaign_overlay, clean_gaming
from gaming import framing, layout
from server.jobs import Worker
from video_editor.timeline import EditList
from video_editor.watermark import (
    finalize_media,
    resolve_config,
    resolve_overlay_rects,
)


class CampaignValidationTests(unittest.TestCase):
    def test_clean_campaign_overlay_defaults_and_clamping(self):
        co = clean_campaign_overlay({
            "asset": "abc123.mp4",
            "slot": "bottom_blur_shelf",
            "x": 1.5,
            "y": -0.2,
            "scale": 0.01,
            "opacity": 2.0,
            "key_mode": "chromakey",
            "key_color": "#00ff00",
            "similarity": 0.99,
            "blend": -1.0,
        })
        self.assertEqual(co["asset"], "abc123.mp4")
        self.assertEqual(co["x"], 1.0)
        self.assertEqual(co["y"], 0.0)
        self.assertEqual(co["scale"], 0.05)
        self.assertEqual(co["opacity"], 1.0)
        self.assertEqual(co["key_color"], "0x00FF00")
        self.assertEqual(co["similarity"], 0.8)
        self.assertEqual(co["blend"], 0.0)
        self.assertTrue(co["despill"])

    def test_clean_campaign_music_volume_only_and_full(self):
        self.assertIsNone(clean_campaign_music({"orig_volume": 1.0, "strip_original_music": False}))
        muted = clean_campaign_music({"orig_volume": 0.0})
        self.assertEqual(muted["orig_volume"], 0.0)
        full = clean_campaign_music({
            "asset": "track01.mp3",
            "music_volume": 0.22,
            "orig_volume": 0.75,
            "duck": False,
            "start_offset": 12.5,
            "strip_original_music": True,
        })
        self.assertEqual(full["asset"], "track01.mp3")
        self.assertEqual(full["music_volume"], 0.22)
        self.assertEqual(full["orig_volume"], 0.75)
        self.assertFalse(full["duck"])
        self.assertEqual(full["start_offset"], 12.5)
        self.assertTrue(full["strip_original_music"])

    def test_clean_gaming_allows_split_fit(self):
        g = clean_gaming({"preset": "split_fit", "divider": 0.32, "game_fit": "fit", "caption_y": 0.52})
        self.assertEqual(g["preset"], "split_fit")
        self.assertEqual(g["game_fit"], "fit")
        self.assertEqual(g["caption_y"], 0.52)


class SplitFitAndCamCropTests(unittest.TestCase):
    def test_split_fit_layout_keeps_full_hud(self):
        p = layout.plan(
            1920,
            1080,
            {"preset": "split_fit", "cam": [0.0, 0.43, 0.20, 0.22], "game_anchor": "top"},
            heads={"cam": (180.0, 480.0, 620.0)},
        )
        self.assertEqual(p.preset, "split_fit")
        self.assertEqual(p.kind, "split")
        game_el = p.element("game")
        self.assertIsNotNone(game_el)
        self.assertEqual(game_el.fit, "contain")
        self.assertGreaterEqual(game_el.src[2], 1400)

    def test_cam_crop_edge_safe_centers_offcenter_corner_head(self):
        # Corner cam box 0..380px x 460..700px (width/height = 1.58 < 1.759 split dest aspect)
        # Head sitting near the left edge (hx = 95px instead of 190px)
        dest = (0, 0, 1080, 614)
        safe = {"top": 180, "bottom": 420}
        box = (0, 460, 380, 240)
        head = (95.0, 495.0, 605.0)
        crop, _shift = framing.cam_crop(box, head, dest, safe)
        # Crop shrinks symmetrically around hx so crop aspect < dest aspect -> contain mode
        self.assertLess(crop[2], 360)
        self.assertAlmostEqual(crop[0] + crop[2] / 2.0, head[0], delta=4.0)

    def test_cam_crop_centered_stays_full_bleed_cover(self):
        dest = (0, 0, 1080, 614)
        safe = {"top": 180, "bottom": 420}
        box = (0, 460, 380, 240)
        head = (190.0, 495.0, 605.0)
        crop, _shift = framing.cam_crop(box, head, dest, safe)
        self.assertEqual(crop[2], 380)


class TimelineAndWatermarkTests(unittest.TestCase):
    def test_editlist_needs_timeline_pass_skips_hook_and_music_only(self):
        e = EditList.from_dict(
            {"hook": {"text": "INSANE CLUTCH?!", "seconds": 15.0}, "music": {"path": "x.mp3", "volume": 0.2}},
            duration=20.0,
        )
        self.assertIsNotNone(e)
        self.assertFalse(e.needs_timeline_pass())
        self.assertIsNone(e.without_music())

        e2 = EditList.from_dict(
            {"speed": 1.25, "music": {"path": "x.mp3", "volume": 0.2}},
            duration=20.0,
        )
        self.assertTrue(e2.needs_timeline_pass())
        stripped = e2.without_music()
        self.assertIsNotNone(stripped)
        self.assertIsNone(stripped.music)
        self.assertAlmostEqual(stripped.speed, 1.25)

    def test_resolve_config_split_fit_uses_split_seam(self):
        r = resolve_config({"type": "image", "image_asset": "logo.png", "position": "safe_top_center"}, layout="split_fit")
        self.assertEqual(r["position"], "custom")
        self.assertEqual(r["y"], 0.355)

    def test_resolve_overlay_rects_flags_collisions_and_clears_safe_shelf(self):
        safe = resolve_overlay_rects(
            {"slot": "bottom_blur_shelf", "x": 0.50, "y": 0.75, "scale": 0.45},
            watermark_cfg={"type": "image", "image_asset": "w.png", "position": "safe_top_center"},
            layout="split_fit",
            caption_y=0.52,
        )
        self.assertEqual(safe, [])

        bad = resolve_overlay_rects(
            {"slot": "custom", "x": 0.85, "y": 0.52, "scale": 0.30},
            watermark_cfg={"type": "image", "image_asset": "w.png", "position": "safe_top_center"},
            layout="split_fit",
            caption_y=0.52,
        )
        self.assertTrue(any("x > 0.80" in w for w in bad))
        self.assertTrue(any("captions" in w for w in bad))


class BatchMergeAndFinalizeOrderTests(unittest.TestCase):
    def test_worker_merge_batch_patch_preserves_boxes_and_hook(self):
        w = Worker.__new__(Worker)
        w.config = {"clips": {"watermark": {"type": "image", "image_asset": "28b4dc654df23460.png"}}}
        opts = {
            "gaming": {"by": "user", "cam": [0.01, 0.40, 0.21, 0.25], "game_box": [0.22, 0.0, 0.59, 1.0], "preset": "split"},
            "edit": {"hook": {"text": "KEEP ME", "seconds": 18.0}},
            "watermark": {"type": "image", "image_asset": "28b4dc654df23460.png", "position": "safe_top_center"},
        }
        merged = w._merge_batch_patch(
            opts,
            {
                "watermark_mode": "hide",
                "gaming_style": {"preset": "split_fit", "game_fit": "fit", "caption_y": 0.52},
                "campaign_overlay": {"asset": "sponsor.png", "x": 0.5, "y": 0.78, "scale": 0.45},
                "campaign_music": {"asset": "song.mp3", "music_volume": 0.15, "orig_volume": 0.8, "duck": True},
            },
        )
        self.assertEqual(merged["watermark"], {})
        self.assertEqual(merged["gaming"]["cam"], [0.01, 0.40, 0.21, 0.25])
        self.assertEqual(merged["gaming"]["game_box"], [0.22, 0.0, 0.59, 1.0])
        self.assertEqual(merged["gaming"]["preset"], "split_fit")
        self.assertEqual(merged["edit"]["hook"]["text"], "KEEP ME")
        self.assertEqual(merged["campaign_overlay"]["asset"], "sponsor.png")
        self.assertEqual(merged["campaign_music"]["asset"], "song.mp3")

    def test_finalize_media_runs_demucs_before_music_mix_and_handles_zero_orig_vol(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            vid = d / "clip.mp4"
            mus = d / "track.mp3"
            vid.write_bytes(b"0")
            mus.write_bytes(b"1")
            call_order = []

            def fake_strip(p):
                call_order.append("demucs")
                return True

            def fake_sub(cmd, *a, **kw):
                call_order.append(("ffmpeg", cmd))
                # Write dummy .wm.mp4 so _replace_with_retry succeeds
                out = Path(cmd[-1])
                out.write_bytes(b"ok")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with (
                mock.patch("analysis.safety.strip_music_demucs", side_effect=fake_strip),
                mock.patch("video_editor.watermark._probe_media", return_value=(15.0, True)),
                mock.patch("video_editor.watermark.subprocess.run", side_effect=fake_sub),
            ):
                finalize_media(
                    vid,
                    {},
                    (1080, 1920),
                    d,
                    campaign_music={
                        "path": str(mus),
                        "music_volume": 0.2,
                        "orig_volume": 0.0,
                        "duck": True,
                        "strip_original_music": True,
                    },
                )

            self.assertEqual(call_order[0], "demucs")
            self.assertEqual(call_order[1][0], "ffmpeg")
            cmd = call_order[1][1]
            self.assertIn("-c:v", cmd)
            self.assertEqual(cmd[cmd.index("-c:v") + 1], "copy")
            fc = cmd[cmd.index("-filter_complex") + 1]
            self.assertIn("loudnorm=", fc)
            self.assertNotIn("sidechaincompress", fc)


class HitlSummaryEndpointTests(unittest.TestCase):
    def test_hitl_summary_returns_zero_for_missing_dirs_and_counts_mp4s(self):
        from fastapi.testclient import TestClient
        import server.api as api_mod

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            data_dir.mkdir(parents=True)
            fake_api_file = root / "server" / "api.py"
            fake_api_file.parent.mkdir(parents=True)
            fake_api_file.write_text("", encoding="utf-8")

            app = api_mod.create_app({"paths": {"data_dir": str(data_dir)}, "clips": {}, "llm": {}}, root / "settings.yaml")
            client = TestClient(app, base_url="http://127.0.0.1:8765")
            with mock.patch.object(api_mod, "__file__", str(fake_api_file)):
                r0 = client.get("/hitl/summary")
                self.assertEqual(r0.status_code, 200)
                self.assertEqual(r0.json(), {"pending_review": 0, "approved_ready": 0})

                pdir = root / "queue" / "02_pending_review"
                adir = root / "queue" / "03_approved_ready"
                pdir.mkdir(parents=True)
                adir.mkdir(parents=True)
                (pdir / "a.mp4").write_bytes(b"1")
                (pdir / "a_meta.json").write_text("{}", encoding="utf-8")
                (pdir / "b.mp4").write_bytes(b"2")
                (adir / "c.mp4").write_bytes(b"3")

                r1 = client.get("/hitl/summary")
                self.assertEqual(r1.status_code, 200)
                self.assertEqual(r1.json(), {"pending_review": 2, "approved_ready": 1})


class PackageGetEndpointTests(unittest.TestCase):
    def test_get_package_reads_disk_json_and_inmemory_fallback_without_writes(self):
        from fastapi.testclient import TestClient
        import server.api as api_mod
        from core.state import StateDB

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            data_dir.mkdir(parents=True)
            db = StateDB(data_dir / "state.db")
            try:
                db.upsert_video("vid1", "ch1", "Foltyn plays GTA 6", "FoltynGaming3")
                clip_a = data_dir / "clip_a.mp4"
                clip_b = data_dir / "clip_b.mp4"
                clip_a.write_bytes(b"mp4a")
                clip_b.write_bytes(b"mp4b")
                (data_dir / "clip_a_meta.json").write_text(
                    json.dumps({"clip_file": "clip_a.mp4", "titles": {"pattern_1_reaction": "Disk Cached Title #GTA6 #Shorts"}}),
                    encoding="utf-8",
                )
                id_a = db.add_clip("vid1", 10.0, 25.0, 88, "INSANE ESCAPE?!", str(clip_a), title="Clip A", description="Desc A", hashtags="[]")
                id_b = db.add_clip("vid1", 30.0, 95.0, 91, "CRAZY STUNT?!", str(clip_b), title="Clip B", description="Desc B", hashtags="[]")
                db.set_clip(id_b, scores=json.dumps({"safety": {"music_copyright_risk": True, "gore_safety_warning": True, "warning_range": "00:10-00:15"}}))
            finally:
                db.close()

            app = api_mod.create_app({"paths": {"data_dir": str(data_dir)}, "clips": {}, "llm": {}}, root / "settings.yaml")
            client = TestClient(app, base_url="http://127.0.0.1:8765")

            # 1. Disk hit: returns cached _meta.json without invoking build_package
            with mock.patch("publish.wantedfeed_packager.build_package", side_effect=AssertionError("should not rebuild")):
                r_disk = client.get(f"/clips/{id_a}/package")
            self.assertEqual(r_disk.status_code, 200)
            self.assertEqual(r_disk.json()["source"], "disk")
            self.assertEqual(r_disk.json()["titles"]["pattern_1_reaction"], "Disk Cached Title #GTA6 #Shorts")

            # 2. Missing _meta.json: in-memory fallback with llm=None, zero files created on disk
            r_mem = client.get(f"/clips/{id_b}/package")
            self.assertEqual(r_mem.status_code, 200)
            payload = r_mem.json()
            self.assertEqual(payload["source"], "generated_preview")
            self.assertFalse(payload["platforms"]["tiktok"]["tiktok_safe"])
            self.assertTrue(payload["platforms"]["tiktok"]["creator_rewards_60s"])
            self.assertFalse((data_dir / "clip_b_meta.json").exists())
            self.assertFalse((data_dir / "clip_b_meta.md").exists())


class FramingEdgeCaseTests(unittest.TestCase):
    def test_batch_split_sets_clip_probe_without_copying_sibling_cam_blindly(self):
        from core.state import StateDB
        from server.jobs import Worker

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            data_dir = root / "data"
            (data_dir / "downloads").mkdir(parents=True)
            (data_dir / "transcripts").mkdir(parents=True)
            (data_dir / "downloads" / "vid1.mp4").write_bytes(b"src")
            (data_dir / "transcripts" / "vid1.json").write_text(json.dumps({"segments": []}), encoding="utf-8")

            db = StateDB(data_dir / "state.db")
            try:
                db.upsert_video("vid1", "ch1", "Foltyn Edited", "FoltynGaming3")
                id_sib = db.add_clip("vid1", 10.0, 25.0, 88, "HOOK", str(data_dir / "sib.mp4"))
                db.set_clip(id_sib, render_opts=json.dumps({
                    "gaming": {"by": "video", "used_cam": [0.01, 0.03, 0.21, 0.33], "layout": "split"}
                }))
                id_target = db.add_clip("vid1", 40.0, 60.0, 90, "HOOK 2", str(data_dir / "tgt.mp4"))
                db.set_clip(id_target, render_opts=json.dumps({
                    "gaming": {"by": "user", "cam": None, "preset": "blurred", "layout": "fill"}
                }))

                w = Worker.__new__(Worker)
                w.config = {"paths": {"data_dir": str(data_dir)}, "clips": {"watermark": {}}}
                prep = w._prepare_rerender(db, {
                    "clip_id": id_target,
                    "batch_patch": {"gaming_style": {"preset": "split_fit", "caption_y": 0.52}, "caption_y": 0.52},
                })
                rg = prep["render_opts"]["gaming"]
                self.assertEqual(rg["by"], "clip")
                self.assertIsNone(rg.get("cam"))
                self.assertEqual(rg["_sibling_cams"], [[0.01, 0.03, 0.21, 0.33]])
            finally:
                db.close()

    def test_face_steady_in_box_and_probe_clip_cam_rejects_corner_jump(self):
        import numpy as np
        from gaming import detect

        fake_frames = []
        for i in range(6):
            arr = np.zeros((1080, 1920, 3), dtype=np.uint8)
            arr[0, 0, 0] = i
            fake_frames.append(arr)
        top_left = (0.01, 0.03, 0.21, 0.33)
        top_right = (0.78, 0.03, 0.21, 0.33)

        # Frame detections: face sits in top-left for frames 0..2, then jumps to top-right for 3..5.
        def fake_detect(_model, frame, _conf):
            idx = int(frame[0, 0, 0])
            if idx < 3:
                return [(20, 35, 420, 390, 0.92, (200, 140, 40))]
            return [(1500, 35, 1900, 390, 0.92, (1700, 140, 40))]

        with (
            mock.patch.object(detect, "_spread_frames", return_value=fake_frames),
            mock.patch.object(detect, "_get_model", return_value=object()),
            mock.patch.object(detect, "_steady_cam", return_value=None),
            mock.patch.object(detect, "_detect", side_effect=fake_detect),
        ):
            self.assertIsNone(detect.probe_clip_cam(Path("clip.mp4"), sibling_cams=[list(top_left), list(top_right)]))

        # Now steady face in top-right across all 6 frames -> verified & accepted!
        def steady_right(_model, _frame, _conf):
            return [(1500, 35, 1900, 390, 0.94, (1700, 140, 40))]

        with (
            mock.patch.object(detect, "_spread_frames", return_value=fake_frames),
            mock.patch.object(detect, "_get_model", return_value=object()),
            mock.patch.object(detect, "_steady_cam", return_value=None),
            mock.patch.object(detect, "_detect", side_effect=steady_right),
        ):
            got = detect.probe_clip_cam(Path("clip.mp4"), sibling_cams=[list(top_left), list(top_right)])
            self.assertEqual(got, [round(v, 4) for v in top_right])

    def test_blurred_fallback_resets_split_ass_caption_y_to_bottom_margin(self):
        from gaming import compose, detect, panels, run as gaming_run
        from core import modes
        from video.captions import reset_ass_captions_to_bottom

        with tempfile.TemporaryDirectory() as td:
            ass_path = Path(td) / "cap.ass"
            ass_path.write_text(
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
                "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
                "Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Impact,84,&H00FFFFFF,&H00FFFFFF,&H00000000,&H7F000000,-1,0,0,0,100,100,0,0,1,7,2,5,60,60,0,1\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{\\an5\\pos(540,998)}HELLO WORLD\n",
                encoding="utf-8",
            )
            cfg = {"clips": {"whole": False}, "tracking": {"detector": "yolov8n-pose.pt", "sample_fps": 8.0}}
            g = {"by": "clip", "preset": "split_fit", "caption_y": 0.52, "panels": []}
            with (
                mock.patch.object(detect, "sample_tracks", return_value=({}, 1920, 1080, 30.0, 10.0, 80)),
                mock.patch.object(detect, "candidates", return_value=[]),
                mock.patch.object(detect, "probe_clip_cam", return_value=None),
                mock.patch.object(modes, "probe_size", return_value=(1920, 1080)),
                mock.patch.object(panels, "panels_in_video", return_value=[]),
                mock.patch.object(compose, "render"),
            ):
                kept = gaming_run.render(Path("in.mp4"), Path("out.mp4"), g, cfg, ass_path=ass_path)

            self.assertEqual(kept["used_preset"], "blurred")
            self.assertEqual(kept["layout"], "fill")
            self.assertIsNone(kept.get("caption_y"))
            self.assertTrue(kept.get("_cleared_split_caption_y"))

            ass_text = ass_path.read_text(encoding="utf-8")
            self.assertIn(",2,60,60,300,1", ass_text)
            self.assertNotIn("\\pos(", ass_text)

            # Direct helper sanity check
            reset_ass_captions_to_bottom(ass_path, margin_v=300)
            self.assertIn(",2,60,60,300,1", ass_path.read_text(encoding="utf-8"))

    def test_untouched_ui_default_caption_y_does_not_block_split_052(self):
        from core.pipeline import _is_explicit_caption_y

        ui_default = {
            "font": "Impact",
            "font_size": 84,
            "color": "#FFFFFF",
            "position": "bottom",
            "words_per_caption": 2,
            "uppercase": True,
            "highlight": True,
            "highlight_color": "#FFE600",
            "second_speaker": False,
            "second_speaker_color": "#5CE1FF",
            "caption_y": 0.88,
        }
        g_info = {"by": "video", "cam": [0.01, 0.03, 0.2, 0.3]}
        self.assertFalse(_is_explicit_caption_y(ui_default, g_info))
        self.assertFalse(_is_explicit_caption_y({**ui_default, "caption_y_explicit": False}, g_info))
        self.assertTrue(_is_explicit_caption_y({**ui_default, "caption_y_explicit": True}, g_info))
        self.assertTrue(_is_explicit_caption_y({**ui_default, "caption_y": 0.73}, g_info))
        self.assertTrue(_is_explicit_caption_y(ui_default, {**g_info, "caption_y": 0.73}))


class HookStylesAndDurationTests(unittest.TestCase):
    def test_resolve_hook_seconds_and_style_defaults(self):
        from core.pipeline import _resolve_hook_seconds, _resolve_hook_style

        self.assertEqual(_resolve_hook_seconds({}, 20.0), 3.0)
        self.assertEqual(_resolve_hook_seconds({"captions": {"hook_seconds": 5}}, 20.0), 5.0)
        self.assertAlmostEqual(_resolve_hook_seconds({"captions": {"hook_seconds": "full"}}, 20.0), 20.65)
        self.assertEqual(_resolve_hook_style({}, None), "viral_pop")
        self.assertEqual(_resolve_hook_style({"captions": {"hook_style": "glass_pill"}}, {}), "glass_pill")
        self.assertEqual(_resolve_hook_style({"captions": {"hook_style": "glass_pill"}}, {"style": "tiktok_card"}), "tiktok_card")

    def test_hook_banner_abbreviates_currency_and_caps_words(self):
        from analysis.metadata import _abbreviate_hook_numbers, _clean_hook_banner

        self.assertEqual(_abbreviate_hook_numbers("TWO HUNDRED NINETY THOUSAND DOLLARS ON THE LINE!"), "$290K ON THE LINE!")
        self.assertEqual(_abbreviate_hook_numbers("I NEED THAT $200,000!"), "I NEED THAT $200K!")
        cleaned = _clean_hook_banner("TWO HUNDRED NINETY THOUSAND DOLLARS ON THE LINE!", max_words=5)
        self.assertEqual(cleaned, "$290K ON THE LINE!")
        self.assertLessEqual(len(cleaned.split()), 5)

    def test_hook_token_classification_and_ass_generation(self):
        from video_editor.overlay import classify_hook_tokens, ensure_hook

        classified = classify_hook_tokens("KAI LOST $290K INSANE CLUTCH?!")
        highlights = [(t, tone) for t, tone in classified if tone != "base"]
        self.assertEqual(len(highlights), 2)
        self.assertEqual(highlights[0], ("LOST", "red"))
        self.assertEqual(highlights[1], ("$290K", "gold"))

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ass_pop = ensure_hook(None, root / "pop.ass", {"text": "KAI LOST $290K?!", "seconds": 3.0, "style": "viral_pop"})
            self.assertIsNotNone(ass_pop)
            content = ass_pop.read_text(encoding="utf-8")
            self.assertIn("Style: Hook,Segoe UI Black,58,", content)
            self.assertIn(",1,7,5,8,", content)  # BorderStyle=1, Outline=7, Shadow=5, an=8
            self.assertIn(r"\blur1.2\fscx86\fscy86\t(0,120,", content)
            self.assertIn("&H303BFF&", content)  # Alert Red for LOST
            self.assertIn("&H00E6FF&", content)  # Gold for $290K?!

            # Pill styles must NOT inject ASS lines
            pill_target = root / "pill.ass"
            res = ensure_hook(None, pill_target, {"text": "KAI LOST $290K?!", "seconds": 3.0, "style": "tiktok_card"})
            self.assertIsNone(res)
            self.assertFalse(pill_target.exists())

    def test_render_hook_pill_png_and_finalize_without_watermark(self):
        from PIL import Image
        from video_editor.overlay import render_hook_pill_png
        from video_editor.watermark import finalize_media

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for style_name in ("tiktok_card", "glass_pill"):
                png_path = render_hook_pill_png(
                    {"text": "KAI LOST $290K?!", "seconds": 3.0, "style": style_name},
                    root / f"{style_name}.png",
                    canvas=(1080, 1920),
                )
                self.assertTrue(png_path.is_file())
                with Image.open(png_path) as im:
                    self.assertEqual(im.mode, "RGBA")
                    self.assertLessEqual(im.width, 1080)
                    self.assertGreater(im.height, 40)

            # Verify finalize_media still overlays hook PNG even when watermark cfg={} (hidden watermark)
            vid = root / "clip.mp4"
            vid.write_bytes(b"fake")
            png_path = root / "tiktok_card.png"
            captured_cmds: list[list[str]] = []

            def fake_run(cmd, **_kwargs):
                captured_cmds.append(cmd)
                # Touch output temp file only for actual file render (not GPU lavfi encoder probes)
                out_arg = Path(cmd[-1])
                if out_arg.parent.exists() and str(png_path) in cmd:
                    out_arg.write_bytes(b"rendered")
                return mock.MagicMock(returncode=0, stderr="")

            with (
                mock.patch("video_editor.watermark._probe_media", return_value=(True, 10.0)),
                mock.patch("video_editor.watermark.subprocess.run", side_effect=fake_run),
            ):
                finalize_media(
                    vid,
                    cfg={},
                    canvas=(1080, 1920),
                    asset_dir=root,
                    hook_overlay={"path": png_path, "seconds": 3.0},
                )

            render_cmds = [c for c in captured_cmds if str(png_path) in c]
            self.assertEqual(len(render_cmds), 1)
            fc = " ".join(render_cmds[0])
            self.assertIn("enable='between(t,0,3.000)'", fc)
            self.assertIn(str(png_path), render_cmds[0])

    def test_edit_list_preserves_hook_style(self):
        from video_editor.timeline import EditList

        el = EditList.from_dict({"hook": {"text": "NO WAY", "seconds": 3, "style": "glass_pill"}}, 20.0)
        self.assertEqual(el.hook["style"], "glass_pill")
        el_bad = EditList.from_dict({"hook": {"text": "NO WAY", "seconds": 3, "style": "unknown"}}, 20.0)
        self.assertEqual(el_bad.hook["style"], "viral_pop")


if __name__ == "__main__":
    unittest.main()
