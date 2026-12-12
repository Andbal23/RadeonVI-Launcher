import json
import string
import unittest

from radeonvi_launcher import i18n
from radeonvi_launcher.i18n import AREAS, LANGUAGES, Translator, detect_language
from radeonvi_launcher.paths import resource_dir
from tests.unit.fixtures import fixture

CATALOG = fixture("i18n")


class DetectLanguageTest(unittest.TestCase):
    def test_locale_variables(self) -> None:
        self.assertEqual(detect_language({"LANG": "hu_HU.UTF-8"}), "hu")
        self.assertEqual(detect_language({"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(detect_language({"LANG": "de_DE.UTF-8"}), "en")
        self.assertEqual(detect_language({}), "en")
        self.assertEqual(detect_language({"LANG": "C.UTF-8"}), "en")

    def test_precedence(self) -> None:
        env = {"LANG": "en_US.UTF-8", "LC_ALL": "hu_HU.UTF-8"}
        self.assertEqual(detect_language(env), "hu")
        env = {"LANGUAGE": "hu:en", "LC_ALL": "en_US.UTF-8"}
        self.assertEqual(detect_language(env), "hu")
        env = {"LANGUAGE": "", "LC_MESSAGES": "hu_HU@euro", "LANG": "en_US"}
        self.assertEqual(detect_language(env), "hu")

    def test_c_locale_is_skipped(self) -> None:
        self.assertEqual(detect_language({"LC_ALL": "C", "LANG": "hu_HU.UTF-8"}), "hu")


class TranslatorTest(unittest.TestCase):
    def make(self, lang: str = "en") -> Translator:
        return Translator(CATALOG, language=lang)

    def test_basic_lookup_and_format(self) -> None:
        t = self.make("en")
        self.assertEqual(t.tr("common.ok"), "OK")
        self.assertEqual(t.tr("common.greeting", name="Ada"), "Hello, Ada!")
        t.set_language("hu")
        self.assertEqual(t.tr("common.ok"), "Rendben")
        self.assertEqual(t.tr("common.greeting", name="Ada"), "Szia, Ada!")

    def test_fallback_to_english_then_key(self) -> None:
        t = self.make("hu")
        self.assertEqual(t.tr("common.only_en"), "English only")
        self.assertEqual(t.tr("common.nope"), "common.nope")
        self.assertIn("common.nope", t.missing())
        self.assertNotIn("common.only_en", t.missing())

    def test_missing_placeholder_never_raises(self) -> None:
        t = self.make("en")
        self.assertEqual(t.tr("common.greeting"), "Hello, {name}!")
        self.assertEqual(t.tr("common.greeting", other=1), "Hello, {name}!")

    def test_plurals(self) -> None:
        t = self.make("en")
        self.assertEqual(t.tr("common.items", count=1), "1 item")
        self.assertEqual(t.tr("common.items", count=3), "3 items")
        self.assertEqual(t.tr("common.items", count=0), "0 items")
        self.assertEqual(t.tr("common.items"), "{count} items")
        t.set_language("hu")
        self.assertEqual(t.tr("common.items", count=3), "3 elem")

    def test_bad_files_and_values_are_ignored(self) -> None:
        t = self.make("hu")  # hu/play.json is invalid JSON, en/play.json is a list
        self.assertEqual(t.tr("play.anything"), "play.anything")
        en = Translator(CATALOG, language="en")
        self.assertNotIn("setup.not_a_string", en.keys("en"))
        self.assertEqual(en.tr("setup.title"), "Setup")
        self.assertEqual(en.tr("setup.nested_obj_is_plural", count=2), "2 checks")

    def test_language_selection_and_listeners(self) -> None:
        t = self.make("en")
        seen: list[str] = []
        unsubscribe = t.on_language_changed(seen.append)
        self.assertEqual(t.set_language("hu"), "hu")
        self.assertEqual(t.set_language("hu"), "hu")  # no change -> no event
        self.assertEqual(t.set_language("auto", env={"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(t.requested, "auto")
        self.assertEqual(seen, ["hu", "en"])
        unsubscribe()
        t.set_language("hu")
        self.assertEqual(seen, ["hu", "en"])

    def test_unknown_language_means_auto(self) -> None:
        t = self.make("en")
        self.assertEqual(t.set_language("xx", env={"LANG": "hu_HU.UTF-8"}), "hu")
        self.assertEqual(t.requested, "auto")
        self.assertEqual(t.set_language(None, env={}), "en")

    def test_reload_picks_up_changes(self) -> None:
        t = self.make("en")
        t.tr("common.nope")
        t.reload()
        self.assertEqual(t.missing(), frozenset())


class ModuleApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = i18n.translator()

    def tearDown(self) -> None:
        i18n.install(self._saved)

    def test_install_and_tr(self) -> None:
        i18n.install(Translator(CATALOG, language="hu"))
        self.assertEqual(i18n.tr("common.ok"), "Rendben")
        self.assertEqual(i18n.current_language(), "hu")
        self.assertEqual(i18n.set_language("en"), "en")
        self.assertEqual(i18n.tr("common.ok"), "OK")


class BundledCatalogTest(unittest.TestCase):
    """Phase 0 layout: every area exists for every language and is a JSON object."""

    def test_every_area_file_exists_and_is_object(self) -> None:
        root = resource_dir("i18n")
        for lang in LANGUAGES:
            for area in AREAS:
                path = root / lang / f"{area}.json"
                self.assertTrue(path.is_file(), path)
                data = json.loads(path.read_text(encoding="utf-8"))
                self.assertIsInstance(data, dict, path)

    def test_key_and_placeholder_parity(self) -> None:
        root = resource_dir("i18n")
        fmt = string.Formatter()

        def fields(value: object) -> set[str]:
            texts = value.values() if isinstance(value, dict) else [value]
            return {f for text in texts for _, f, _, _ in fmt.parse(str(text)) if f}

        for area in AREAS:
            en = json.loads((root / "en" / f"{area}.json").read_text(encoding="utf-8"))
            hu = json.loads((root / "hu" / f"{area}.json").read_text(encoding="utf-8"))
            self.assertEqual(set(en), set(hu), f"key mismatch in {area}")
            for key in en:
                self.assertEqual(fields(en[key]), fields(hu[key]), f"{area}.{key}")

    def test_page_titles_resolve(self) -> None:
        from radeonvi_launcher.ui.pages import PAGES

        for lang in LANGUAGES:
            t = Translator(language=lang)
            for page in PAGES:
                self.assertNotEqual(t.tr(page.title_key), page.title_key, (lang, page.id))


if __name__ == "__main__":
    unittest.main()
