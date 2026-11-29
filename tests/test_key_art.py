import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from scripts import key_art as ka


def png(width, height, color=(200, 30, 30)):
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, "PNG")
    return buffer.getvalue()


class Resp:
    def __init__(self, payload=None, content=b""):
        self.payload, self.content = payload, content

    def json(self):
        return self.payload

    def raise_for_status(self):
        pass


class FakeSession:
    """fortnite.gg list/detail/files and kie.ai createTask/recordInfo."""

    def __init__(self, assets, details, files, kie_states=("generating", "success")):
        self.headers = {}
        self.assets, self.details, self.files = assets, details, files
        self.kie_states = list(kie_states)
        self.created = []
        self.gets = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.gets.append(url)
        if url == ka.LIST_URL:
            return Resp({"assets": self.assets})
        if url.startswith("https://fortnite.gg/assets?detail="):
            return Resp(self.details[int(url.rsplit("=", 1)[1])])
        if url == ka.KIE_RECORD:
            state = self.kie_states.pop(0)
            data = {"state": state, "costTime": 9, "creditsConsumed": 4}
            if state == "success":
                data["resultJson"] = json.dumps({"resultUrls": ["https://kie.test/out.png"]})
            return Resp({"code": 200, "data": data})
        return Resp(content=self.files[url])

    def post(self, url, json=None, headers=None, timeout=None):
        self.created.append((url, json, headers))
        return Resp({"code": 200, "data": {"taskId": "t1"}})


class KeyArtTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.patches = [mock.patch.object(ka, "STATE_PATH", root / "key_art.json"),
                        mock.patch.object(ka, "OUT_DIR", root / "artwork"),
                        mock.patch.object(ka.time, "sleep", lambda s: None)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def session(self, **kw):
        assets = [{"id": 7535, "file": "a.png"}, {"id": 7529, "file": "b.jpg"}, {"id": 7308, "file": "c.jpg"}]
        details = {
            7535: {"title": "Fortnite Reload Venture Key Art", "files": [{"full": "https://cdn/a.png"}]},
            7529: {"title": "Fortnite Out of Time Key Art", "files": [{"full": "https://cdn/b.jpg"}]},
            7308: {"title": "Fortnite Ch7 MS1 Key Art", "files": [{"full": "https://cdn/c.jpg"}]},
        }
        files = {"https://cdn/a.png": png(1280, 640), "https://cdn/b.jpg": png(1920, 1080),
                 "https://cdn/c.jpg": png(1920, 1080), "https://kie.test/out.png": png(3840, 2160)}
        return FakeSession(assets, details, files, **kw)

    def test_mode_filter_and_crop(self):
        self.assertEqual(ka.other_mode("Fortnite Reload Venture Key Art"), "Reload")
        self.assertEqual(ka.other_mode("LEGO Fortnite Odyssey"), "LEGO")
        self.assertIsNone(ka.other_mode("Fortnite Ch7 MS1 Key Art"))
        self.assertIsNone(ka.other_mode("Fortnite Golden Week"), "OG only as a whole word")
        img = Image.new("RGB", (3840, 2160))
        img.paste((255, 0, 0), (0, 0, 3840, 300))
        hero = ka.crop_hero(img)
        self.assertEqual(hero.size, (3840, 1240))
        self.assertEqual(hero.getpixel((10, 10)), (255, 0, 0), "top = (2160-1240)*0.3 = 276: 24 rows of red remain")
        self.assertEqual(hero.getpixel((10, 30)), (0, 0, 0))
        self.assertEqual(ka.crop_hero(Image.new("RGB", (5000, 1000))).size, (3840, 1240), "very wide: cover by height")

    def test_publishes_upscaled_newest_qualifying_key_art(self):
        session = self.session()
        with mock.patch.dict("os.environ", {"KIE_API_KEY": "k"}):
            self.assertEqual(ka.main(session), 0)
        url, body, headers = session.created[0]
        self.assertEqual(body, {"model": "kie/image-upscale", "input": {"image_url": "https://cdn/b.jpg", "upscale_factor": "2"}})
        self.assertEqual(headers["Authorization"], "Bearer k")
        info = json.loads((ka.OUT_DIR / ka.INFO_FILE).read_text(encoding="utf-8"))
        data = (ka.OUT_DIR / ka.HERO_FILE).read_bytes()
        self.assertEqual((info["id"], info["title"], info["upscaled"]), (7529, "Fortnite Out of Time Key Art", True))
        self.assertEqual(info["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(Image.open(io.BytesIO(data)).size, (3840, 1240))
        self.assertEqual(json.loads(ka.STATE_PATH.read_text())["seen_id"], 7535)

        again = self.session()
        self.assertEqual(ka.main(again), 0)
        self.assertEqual(again.created, [], "nothing new: no upscale")
        self.assertEqual(again.gets, [ka.LIST_URL], "only the list is read")

    def test_without_api_key_nothing_is_published_and_it_retries(self):
        session = self.session()
        with mock.patch.dict("os.environ", {"KIE_API_KEY": ""}):
            self.assertEqual(ka.main(session), 0)
        self.assertFalse((ka.OUT_DIR / ka.HERO_FILE).exists())
        self.assertFalse(ka.STATE_PATH.exists(), "seen id not advanced past the unpublished key art")

    def test_failed_upscale_raises(self):
        session = self.session(kie_states=("fail",))
        with mock.patch.dict("os.environ", {"KIE_API_KEY": "k"}), self.assertRaises(ka.KieError):
            ka.main(session)
        self.assertFalse(ka.STATE_PATH.exists())


if __name__ == "__main__":
    unittest.main()
