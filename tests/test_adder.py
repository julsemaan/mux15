import unittest

from mux15.adder import ADD_HOST, Adder, create_name
from mux15.names import Target
from mux15.sessions import MUX15_MISSING
from mux15.workspace import Host, Session, Workspace


def adder_workspace(**changes) -> Workspace:
    hosts = (
        Host("", True, True, None, ("main", "notes")),
        Host("dev-box", True, True, None, ("fix-login", "deploy")),
        Host("pending", False, False, "connecting…"),
        Host("bare", False, True, MUX15_MISSING),
        Host("down", False, False, "auth failed"),
    )
    tracked = (Session(Target("ssh", "deploy", "dev-box"), "$1", "/remote"),)
    return Workspace(changes.get("sessions", tracked), hosts=changes.get("hosts", hosts))


def view(adder):
    return [(row.kind, row.key) for row in adder.rows]


class AdderTest(unittest.TestCase):
    def setUp(self):
        self.adder = Adder(adder_workspace())

    def test_tree_lists_hosts_in_order_with_reasons_and_add_host_last(self):
        rows = self.adder.rows
        self.assertEqual([row.label for row in rows if row.kind == "host"],
                         ["localhost", "dev-box", "pending: connecting…", "bare: mux15 missing", "down: auth failed"])
        self.assertEqual(rows[-1].key, ADD_HOST)
        self.assertEqual(rows[1].label, "main @localhost")
        self.assertTrue(all(row.expanded for row in rows if row.kind == "host" and row.has_children))
        self.assertFalse(any(row.has_children for row in rows if row.key in (("pending",), ("down",), ("bare",))))
        self.assertFalse(next(row for row in rows if row.key == ("down",)).available)

    def test_tracked_sessions_are_marked(self):
        tracked = {row.key for row in self.adder.rows if row.tracked}
        self.assertEqual(tracked, {("dev-box", "deploy")})

    def test_one_term_offers_create_on_every_addable_host_at_top(self):
        self.adder.set_query("fix")
        creates = [row.key for row in self.adder.rows if row.kind == "create"]
        self.assertEqual(creates, [("dev-box", "fix"), ("", "fix"), ("bare", "fix")])
        dev = [row.key for row in self.adder.rows if row.key[:1] == ("dev-box",)]
        self.assertEqual(dev, [("dev-box",), ("dev-box", "fix"), ("dev-box", "fix-login")])
        # The best session wins the initial selection over create rows.
        self.assertEqual(self.adder.selected, ("dev-box", "fix-login"))

    def test_terms_matching_a_host_narrow_creation_to_that_host(self):
        self.adder.set_query("fix dev")
        self.assertEqual([row.key for row in self.adder.rows if row.kind == "create"], [("dev-box", "fix")])
        self.adder.set_query("fix new dev")
        self.assertFalse(any(row.kind == "create" for row in self.adder.rows))

    def test_first_word_is_the_name_even_when_it_matches_a_host(self):
        self.adder.set_query("dev dev-box")
        self.assertEqual([row.key for row in self.adder.rows if row.kind == "create"], [("dev-box", "dev")])
        hosts = (Host("api", True, True, None), Host("prod", True, True, None))
        adder = Adder(adder_workspace(sessions=(), hosts=hosts))
        adder.set_query("api prod")
        self.assertEqual([row.key for row in adder.rows if row.kind == "create"], [("prod", "api")])
        self.assertEqual(adder.selected, ("prod", "api"))

    def test_create_row_hidden_for_invalid_or_existing_name(self):
        self.adder.set_query("bad.name")
        self.assertFalse(any(row.kind == "create" for row in self.adder.rows))
        self.adder.set_query("main")
        creates = [row.key for row in self.adder.rows if row.kind == "create"]
        self.assertNotIn(("", "main"), creates)
        self.assertIn(("dev-box", "main"), creates)
        self.assertIsNone(create_name(Host("down", False, False, "auth failed"), ["x"]))

    def test_create_keeps_query_case(self):
        self.adder.set_query("MyProject DEV")
        self.assertEqual([row.key for row in self.adder.rows if row.kind == "create"], [("dev-box", "MyProject")])

    def test_without_matches_selection_goes_to_first_create_row(self):
        self.adder.set_query("zzz")
        self.assertEqual(self.adder.selected, ("", "zzz"))
        self.assertEqual(self.adder.selected_row.target, Target("local", "zzz"))

    def test_ranking_puts_the_best_group_first(self):
        self.adder.set_query("deploy")
        self.assertEqual(self.adder.rows[0].key, ("dev-box",))
        self.assertEqual(self.adder.selected, ("dev-box", "deploy"))

    def test_update_keeps_selection_by_key(self):
        self.adder.set_query("fix")
        self.adder.select(("dev-box", "fix"))
        hosts = adder_workspace().hosts
        hosts = (hosts[0], Host("dev-box", True, True, None, ("fix-login", "deploy", "other"))) + hosts[2:]
        self.adder.update(adder_workspace(hosts=hosts))
        self.assertEqual(self.adder.selected, ("dev-box", "fix"))
        # The created session takes over the create row's key.
        hosts = (hosts[0], Host("dev-box", True, True, None, ("fix", "fix-login"))) + hosts[2:]
        self.adder.update(adder_workspace(hosts=hosts))
        self.assertEqual(self.adder.selected_row.kind, "session")

    def test_first_snapshot_chooses_best_match_for_early_query(self):
        adder = Adder(Workspace(loading=True))
        adder.set_query("fix")
        adder.update(adder_workspace())
        self.assertEqual(adder.selected, ("dev-box", "fix-login"))

    def test_toggle_collapses_host_and_move_clamps(self):
        self.adder.select(("", "main"))
        self.adder.toggle()
        self.assertEqual(self.adder.selected, ("",))
        self.assertNotIn(("", "main"), [row.key for row in self.adder.rows])
        self.adder.toggle()
        self.assertIn(("", "main"), [row.key for row in self.adder.rows])
        self.adder.move(-10)
        self.assertEqual(self.adder.selected, ("",))
        self.adder.move(100)
        self.assertEqual(self.adder.selected, ADD_HOST)

    def test_summary_says_what_enter_does(self):
        def summary(key):
            return next(row.summary for row in self.adder.rows if row.key == key)

        for key, expected in (("dev-box", "deploy"), "Switch to deploy on dev-box"), \
                (("", "main"), "Track and open main on localhost"), \
                (("",), "Collapse localhost"), (("pending",), "pending"), \
                (("down",), "Authenticate down"), (ADD_HOST, "Add host"):
            self.assertEqual(summary(key), expected)
        self.adder.toggle(("",))
        self.assertEqual(summary(("",)), "Expand localhost")
        self.adder.set_query("feat-x")
        self.assertEqual(summary(("", "feat-x")), "Create feat-x on localhost")

    def test_no_hosts_still_offers_add_host(self):
        adder = Adder(Workspace())
        self.assertEqual(view(adder), [("add_host", ADD_HOST)])
        self.assertEqual(adder.selected, ADD_HOST)


if __name__ == "__main__":
    unittest.main()
