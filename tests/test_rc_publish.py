import unittest
from unittest.mock import patch
from scripts import rc_publish as p


class PublishTests(unittest.TestCase):
    def test_pagination_119_assets(self):
        expected = {f"file-{n}": {"size": n+1, "digest": f"sha256:{n:064x}"} for n in range(119)}
        assets = [{"name": name, **item, "state": "uploaded"} for name, item in expected.items()]
        with patch.object(p, "api", return_value=[assets[:100], assets[100:]]) as api:
            self.assertEqual(p.verify_uploaded(expected, p.pages("assets?per_page=100")), 119)
            api.assert_called_once_with("--paginate", "--slurp", "assets?per_page=100")
        with self.assertRaisesRegex(RuntimeError, "missing="):
            p.verify_uploaded(expected, assets[:100])
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            p.verify_uploaded(expected, assets + assets[:1])
        for field, value in (("digest", "bad"), ("size", 0), ("state", "starter")):
            changed = [dict(a) for a in assets]
            changed[-1][field] = value
            with self.assertRaisesRegex(RuntimeError, "Uploaded asset not verified"):
                p.verify_uploaded(expected, changed)
        with self.assertRaisesRegex(RuntimeError, "unexpected="):
            p.verify_uploaded(expected, assets + [{"name": "unexpected"}])

    def test_invalid_pagination_shape(self):
        with patch.object(p, "api", return_value={"assets": []}):
            with self.assertRaisesRegex(RuntimeError, "paginated"):
                p.pages("assets")
