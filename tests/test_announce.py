import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import announce


class AnnounceDispatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ann_dir = self.root / "announce"
        self.ann_dir.mkdir()
        self.posted_file = self.ann_dir / "posted.json"

    def tearDown(self):
        self.temp.cleanup()

    def add_announcement(self, slug, telegram=None, vk=None, version=1):
        data = {"format": "teaser", "social_version": version}
        if telegram is not None:
            data["telegram"] = telegram
        if vk is not None:
            data["vk"] = vk
        (self.ann_dir / f"{slug}.json").write_text(
            json.dumps(data), encoding="utf-8"
        )

    def run_main(self, env, posted):
        self.posted_file.write_text(json.dumps(posted), encoding="utf-8")
        with (
            patch.object(announce, "ANN_DIR", self.ann_dir),
            patch.object(announce, "POSTED", self.posted_file),
            patch.object(announce, "wait_live", return_value=True),
            patch.dict("os.environ", env, clear=True),
        ):
            return announce.main()

    def test_vk_single_posts_text_without_photo_or_attachment(self):
        text = "Заголовок\n\nТекст статьи\n\nЧитать полностью: https://example.test/article/"
        with (
            patch.object(announce, "_vk_api", return_value={"post_id": 81}) as api,
            patch.dict("os.environ", {"VK_GROUP_TOKEN": "test-token", "VK_GROUP_ID": "123"}),
        ):
            self.assertEqual(announce.publish_vk_single(text), ("ok", 81))

        api.assert_called_once()
        method, params, token = api.call_args.args
        self.assertEqual(method, "wall.post")
        self.assertEqual(token, "test-token")
        self.assertEqual(params["message"], text)
        self.assertNotIn("attachments", params)

    def test_vk_teaser_posts_text_and_link_without_photo(self):
        with (
            patch.object(announce, "_vk_api", return_value=82) as api,
            patch.dict("os.environ", {"VK_GROUP_TOKEN": "test-token", "VK_GROUP_ID": "123"}),
        ):
            self.assertEqual(
                announce.publish_vk_teaser("Короткий анонс", "https://example.test/article/"),
                ("ok", 82),
            )

        method, params, _token = api.call_args.args
        self.assertEqual(method, "wall.post")
        self.assertIn("Читать полностью: https://example.test/article/", params["message"])
        self.assertNotIn("attachments", params)

    def test_vk_article_copy_has_fixed_text_structure(self):
        link = "https://example.test/blog/vvod-elektrichestva-sip-dom/"
        _telegram, vk = announce.build_single_from_post(
            "vvod-elektrichestva-sip-dom",
            {"hashtags": ["#электрика", "#самара"]},
            link,
        )
        self.assertTrue(vk.startswith("Электрический ввод в дом из СИП-панелей:"))
        self.assertIn("\n\n— ", vk)
        self.assertIn("Читать полностью: " + link, vk)
        self.assertTrue(vk.endswith("#электрика #самара"))

    def test_merge_scope_does_not_retry_older_incomplete_announcements(self):
        self.add_announcement("sip", "new telegram", "new vk")
        self.add_announcement("elektrokotel", "old telegram", "old vk")
        self.add_announcement("obogrev", "roof telegram", "roof vk")
        posted = {
            "elektrokotel": {"telegram": "ok"},
            "obogrev": {"telegram": "ok"},
        }
        with (
            patch.object(announce, "publish_telegram_teaser", return_value=("ok", 50)) as tg,
            patch.object(announce, "publish_vk_teaser", return_value=("ok", 70)) as vk,
        ):
            self.assertEqual(self.run_main({"ANNOUNCE_SLUGS": "sip"}, posted), 0)

        tg.assert_called_once()
        vk.assert_called_once()
        self.assertIn("new telegram", tg.call_args.args[0])
        self.assertIn("new vk", vk.call_args.args[0])
        saved = json.loads(self.posted_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["elektrokotel"], {"telegram": "ok"})
        self.assertEqual(saved["obogrev"], {"telegram": "ok"})

    def test_fresh_legacy_partial_delivery_skips_telegram_and_sends_vk(self):
        self.add_announcement("article", "telegram copy", "vk copy")
        old_journal = {}
        fresh_main_journal = {"article": {"telegram": "ok"}}
        self.assertNotIn("article", old_journal)
        self.assertNotIn("social_version", fresh_main_journal["article"])

        with (
            patch.object(announce, "publish_telegram_teaser") as tg,
            patch.object(announce, "publish_vk_teaser", return_value=("ok", 74)) as vk,
        ):
            self.assertEqual(
                self.run_main({"ANNOUNCE_SLUGS": "article"}, fresh_main_journal),
                0,
            )

        tg.assert_not_called()
        vk.assert_called_once()
        saved = json.loads(self.posted_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["article"]["telegram"], "ok")
        self.assertEqual(saved["article"]["vk"], "ok")

    def test_vk_only_retry_does_not_send_telegram_again(self):
        self.add_announcement("article", "telegram copy", "vk copy")
        posted = {"article": {"telegram": "ok", "telegram_message_id": 345}}
        with (
            patch.object(announce, "publish_telegram_teaser") as tg,
            patch.object(announce, "publish_vk_teaser", return_value=("ok", 72)) as vk,
        ):
            self.assertEqual(
                self.run_main(
                    {"ANNOUNCE_SLUGS": "article", "ANNOUNCE_CHANNEL": "vk"}, posted
                ),
                0,
            )
        tg.assert_not_called()
        vk.assert_called_once()
        saved = json.loads(self.posted_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["article"]["telegram_message_id"], 345)
        self.assertNotIn("vk", posted["article"])

    def test_vk_failure_is_not_recorded_as_success(self):
        self.add_announcement("article", "telegram copy", "vk copy")
        posted = {"article": {"telegram": "ok", "telegram_social_version": 1}}
        with (
            patch.object(announce, "publish_telegram_teaser") as tg,
            patch.object(announce, "publish_vk_teaser", side_effect=RuntimeError("offline")),
        ):
            self.assertEqual(
                self.run_main(
                    {"ANNOUNCE_SLUGS": "article", "ANNOUNCE_CHANNEL": "vk"}, posted
                ),
                1,
            )
        tg.assert_not_called()
        saved = json.loads(self.posted_file.read_text(encoding="utf-8"))
        self.assertNotIn("vk", saved["article"])
        self.assertNotIn("vk_social_version", saved["article"])

    def test_second_run_after_success_does_not_create_duplicates(self):
        self.add_announcement("article", "telegram copy", "vk copy")
        posted = {}
        with (
            patch.object(announce, "publish_telegram_teaser", return_value=("ok", 51)) as tg,
            patch.object(announce, "publish_vk_teaser", return_value=("ok", 73)) as vk,
        ):
            env = {"ANNOUNCE_SLUGS": "article", "ANNOUNCE_CHANNEL": "both"}
            self.assertEqual(self.run_main(env, posted), 0)
            saved = json.loads(self.posted_file.read_text(encoding="utf-8"))
            self.assertEqual(self.run_main(env, saved), 0)

        tg.assert_called_once()
        vk.assert_called_once()
        saved = json.loads(self.posted_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["article"]["telegram_social_version"], 1)
        self.assertEqual(saved["article"]["vk_social_version"], 1)


if __name__ == "__main__":
    unittest.main()
