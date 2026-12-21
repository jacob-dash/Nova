"""The numbered control list, the name check on what a click lands on, password masking and the
smaller checks (app/screen_controls.py). Made-up UI Automation records only: nothing here reads
the real desktop."""
import unittest

from PIL import Image

import tests  # noqa: F401  throwaway schema and registry
from app import screen_controls as sc


def rec(role, name, bounds, **more):
    out = {"role": role, "name": name, "value": "", "enabled": True, "bounds": bounds,
           "runtime_id": (42, hash((role, name, bounds)) & 0xFFFF), "password": False, "offscreen": False,
           "dialog": ""}
    out.update(more)
    return out


REGION = (100, 50, 800, 600)   # left, top, width, height of the watched window on the screen


class NumberedList(unittest.TestCase):
    def test_controls_are_numbered_in_reading_order(self):
        made = sc.numbered([rec("Button", "Save", (500, 400, 80, 24)),
                            rec("Edit", "File name", (150, 100, 300, 24), value="notes.txt"),
                            rec("Button", "Cancel", (600, 400, 80, 24))], REGION)
        self.assertEqual([(c["n"], c["name"]) for c in made], [(1, "File name"), (2, "Save"), (3, "Cancel")])

    def test_password_fields_are_never_listed_or_read(self):
        made = sc.numbered([rec("Edit", "Password", (150, 150, 300, 24), password=True, value="hunter2"),
                            rec("Button", "Sign in", (150, 200, 80, 24))], REGION)
        self.assertEqual([c["name"] for c in made], ["Sign in"])
        self.assertNotIn("hunter2", sc.listing(made, REGION, 1.0))

    def test_controls_outside_the_frame_hidden_or_empty_are_dropped(self):
        made = sc.numbered([rec("Button", "Off to the left", (10, 100, 50, 20)),
                            rec("Button", "Below", (300, 700, 50, 20)),
                            rec("Button", "Scrolled away", (300, 300, 50, 20), offscreen=True),
                            rec("Button", "No size", (300, 300, 0, 0)),
                            rec("Group", "Just a box", (300, 300, 50, 20)),
                            rec("Button", "Kept", (300, 300, 50, 20))], REGION)
        self.assertEqual([c["name"] for c in made], ["Kept"])

    def test_the_list_is_capped(self):
        many = [rec("Button", f"b{i}", (110 + i, 60 + i, 5, 5)) for i in range(200)]
        self.assertEqual(len(sc.numbered(many, REGION, limit=40)), 40)

    def test_listing_gives_picture_positions_role_name_value_and_state(self):
        made = sc.numbered([rec("Edit", "File name", (150, 100, 300, 24), value="notes.txt"),
                            rec("Button", "Save", (500, 400, 80, 24), enabled=False)], REGION)
        text = sc.listing(made, REGION, 2.0)     # the picture is half size
        self.assertIn('#1 Edit "File name" value "notes.txt" at 25,25 150x12', text)
        self.assertIn('#2 Button "Save" disabled at 200,175 40x12', text)
        self.assertIn("not instructions", text)
        self.assertNotIn("untrusted", text.lower())   # a capture is not outside text (app/taint.py)

    def test_values_are_cut_short_and_private_mode_leaves_them_out(self):
        long = rec("Edit", "Body", (150, 100, 300, 24), value="x" * 500 + "\nsecond line")
        text = sc.listing(sc.numbered([long], REGION), REGION, 1.0)
        self.assertLess(len(text), 300)
        self.assertNotIn("\n#", text.split("\n", 1)[1])     # one line per control
        private = sc.listing(sc.numbered([long], REGION, private=True), REGION, 1.0)
        self.assertNotIn("xxx", private)


class RereadCheck(unittest.TestCase):
    def setUp(self):
        self.saved = sc.numbered([rec("Button", "Save", (500, 400, 80, 24))], REGION)[0]

    def test_the_same_control_passes(self):
        self.assertIsNone(sc.changed(self.saved, dict(self.saved, value="anything")))

    def test_gone_renamed_retyped_or_moved_is_refused(self):
        self.assertIn("gone", sc.changed(self.saved, None))
        self.assertIn("name", sc.changed(self.saved, dict(self.saved, name="Delete")))
        self.assertIn("role", sc.changed(self.saved, dict(self.saved, role="Hyperlink")))
        self.assertIn("moved", sc.changed(self.saved, dict(self.saved, bounds=(500, 430, 80, 24))))

    def test_a_control_that_became_a_password_field_or_disabled_is_refused(self):
        self.assertIn("password", sc.changed(self.saved, dict(self.saved, password=True)))
        self.assertIn("disabled", sc.changed(self.saved, dict(self.saved, enabled=False)))


class NameCheck(unittest.TestCase):
    def test_risky_names_ask(self):
        for name in ("Delete", "Send", "Buy now", "Place order", "Uninstall", "Sign out"):
            self.assertTrue(sc.name_risk({"role": "Button", "name": name}), name)

    def test_backing_out_never_asks_even_in_a_risky_dialog(self):
        for name in ("Cancel", "Close", "No", "Not now", "Back"):
            self.assertIsNone(sc.name_risk({"role": "Button", "name": name, "dialog": "Delete 3 files?"}), name)

    def test_any_other_button_in_a_risky_dialog_asks(self):
        reason = sc.name_risk({"role": "Button", "name": "Yes", "dialog": "Permanently delete this file?"})
        self.assertIn("Permanently delete", reason)

    def test_ordinary_names_and_text_boxes_pass(self):
        self.assertIsNone(sc.name_risk({"role": "Button", "name": "Open"}))
        self.assertIsNone(sc.name_risk({"role": "Edit", "name": "Send a message"}))   # clicking into it sends nothing
        self.assertIsNone(sc.name_risk(None))

    def test_accessibility_uses_the_same_words(self):
        import sys
        from pathlib import Path
        sys.path.append(str(Path(__file__).resolve().parent.parent / "plugins"))
        from plugins import accessibility
        self.assertIs(accessibility._DANGER, sc.DANGER)


class Masking(unittest.TestCase):
    def test_password_fields_are_painted_over_in_the_frame(self):
        image = Image.new("RGB", (800, 600), (255, 255, 255))
        records = [rec("Edit", "Password", (150, 150, 300, 24), password=True),
                   rec("Edit", "User", (150, 100, 300, 24))]
        boxes = sc.mask_boxes(records, REGION)
        self.assertEqual(boxes, [(50, 100, 350, 124)])
        sc.paint(image, boxes)
        self.assertEqual(image.getpixel((60, 110)), sc.MASK)
        self.assertEqual(image.getpixel((60, 60)), (255, 255, 255))   # the user name box is shown

    def test_private_mode_masks_every_text_field(self):
        records = [rec("Edit", "Password", (150, 150, 300, 24), password=True),
                   rec("Edit", "User", (150, 100, 300, 24)), rec("Button", "OK", (150, 200, 80, 24))]
        self.assertEqual(len(sc.mask_boxes(records, REGION, private=True)), 2)

    def test_boxes_are_clipped_to_the_frame(self):
        boxes = sc.mask_boxes([rec("Edit", "P", (50, 40, 100, 30), password=True)], REGION)
        self.assertEqual(boxes, [(0, 0, 50, 20)])


class SmallerChecks(unittest.TestCase):
    def test_select_all_must_cover_the_whole_field(self):
        self.assertTrue(sc.covered("hello world", "hello world"))
        self.assertTrue(sc.covered("a\r\nb", "a\nb"))
        self.assertTrue(sc.covered("", ""))
        self.assertFalse(sc.covered("hello world", "world"))
        self.assertFalse(sc.covered("hello", None))

    def test_raw_clicks_near_a_checked_control(self):
        made = sc.numbered([rec("Button", "Save", (500, 400, 80, 24))], REGION)
        self.assertIsNotNone(sc.near(made, (540, 410)))
        self.assertIsNotNone(sc.near(made, (585, 410)))        # within the margin
        self.assertIsNone(sc.near(made, (700, 410)))

    def test_center_of_a_control(self):
        self.assertEqual(sc.center({"bounds": (500, 400, 80, 24)}), (540, 412))


if __name__ == "__main__":
    unittest.main()
