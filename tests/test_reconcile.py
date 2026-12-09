import unittest

from custom_components.piston.reconcile import RESYNC_WINDOW, Reconciliation, ResyncWatch


class ResyncWatchTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.watch = ResyncWatch(clock=lambda: self.now[0])

    def test_the_window_is_ten_seconds(self):
        self.assertEqual(RESYNC_WINDOW, 10)

    def test_only_the_first_frame_of_a_marked_group_is_the_answer(self):
        self.watch.mark({"apps", "power"})
        self.assertTrue(self.watch.take("apps"))
        self.assertFalse(self.watch.take("apps"))
        self.assertFalse(self.watch.take("sensors"))       # not known when the resync was asked for
        self.assertTrue(self.watch.take("power"))

    def test_a_frame_after_the_window_is_an_ordinary_push(self):
        self.watch.mark({"apps"})
        self.now[0] += 10.5
        self.assertFalse(self.watch.take("apps"))

    def test_clear_forgets_the_marks_and_a_new_mark_replaces_them(self):
        self.watch.mark({"apps"})
        self.watch.clear()
        self.assertFalse(self.watch.take("apps"))
        self.watch.mark({"apps"})
        self.watch.mark({"power"})
        self.assertEqual((self.watch.take("apps"), self.watch.take("power")), (False, True))

    def test_nothing_is_marked_before_a_resync(self):
        self.assertFalse(ResyncWatch().take("power"))


class ReconciliationTests(unittest.TestCase):
    def test_starts_empty_and_copies_out(self):
        r = Reconciliation()
        self.assertEqual(r.as_dict(), {"power_corrections": 0, "group_corrections": {}, "last_correction": None,
                                       "resyncs_requested": 0})
        r.group_corrections["apps"] = 1
        out = r.as_dict()
        out["group_corrections"]["apps"] = 5
        self.assertEqual(r.group_corrections, {"apps": 1})
