"""Invented minimal pairs. No public test answers are used to build the reader."""
import unittest

from _relations import read


def message(i, text, key=None, start=0, extra=0):
    return i, key or f"chat/{i}", text, start, start + len(text.encode()) + extra


class Relations(unittest.TestCase):
    def ask(self, question, *texts, day=""):
        sources = [message(i, p) if isinstance(p, str) else p for i, p in enumerate(texts, 1)]
        result = read(question, day, sources)
        by_id = {i: (s.encode(), o) for i, _, s, o, _ in sources}
        for i, pos, length, quote in result["evidence"]:
            body, start = by_id[i]
            self.assertGreater(length, 0)
            self.assertGreaterEqual(pos, start)
            self.assertEqual(len(quote.encode()), length)
            self.assertEqual(body[pos-start:pos-start+length].decode(), quote)
        self.assertEqual(bool(result["proposal"]), bool(result["evidence"]))
        if result["value"] is not None:
            self.assertEqual(result["value"], result["proposal"])
            self.assertFalse(result["reason"])
        else:
            self.assertTrue(result["reason"])
        return result["value"]

    def test_argument_direction(self):
        source = "Nora thanked Jay after the meeting."
        self.assertEqual(self.ask("Who thanked Jay?", source), "Nora")
        self.assertEqual(self.ask("Who did Nora thank?", source), "Jay")
        self.assertIsNone(self.ask("Who did Jay thank?", source))

    def test_person_vs_other_person(self):
        source = "user: I ordered 13 bulbs. My neighbor ordered 31 bulbs."
        self.assertEqual(self.ask("How many bulbs did I order?", source), "13")
        self.assertIsNone(self.ask("How many bulbs did I order?", "user: My neighbor ordered 13 bulbs."))
        self.assertIsNone(self.ask("Where did I travel?", "assistant: I traveled to Rome."))

    def test_explicit_correction_is_different_from_recency(self):
        q = "Where is my studio?"
        first = "2025-01-15 user: My studio is in Rome."
        other = "2025-02-26 user: My studio is in Bern."
        edit = "2025-02-26 user: Correction, my studio is now in Bern."
        self.assertIsNone(self.ask(q, first, other))
        self.assertEqual(self.ask(q, first, edit), "Bern")
        self.assertEqual(self.ask(q, edit, first), "Bern")
        self.assertEqual(self.ask(q, first, edit, day="2025-01-19"), "Rome")
        self.assertIsNone(self.ask(q, first, edit.replace("2025-02-26", "2025-01-15")))

    def test_clipping_and_offsets(self):
        self.assertIsNone(self.ask("Where is the studio?", message(8, "The studio is in Bern.", start=5)))
        self.assertIsNone(self.ask("Where is the studio?", message(8, "The studio is in Bern", extra=1)))
        self.assertEqual(self.ask("Where is the studio?", message(5, "é… done. The studio is in Bern.", start=7)),
                         "Bern")
        self.assertEqual(self.ask("What did I name my bicycle?", 'user: 🚲 I named my bicycle "Copper Sky".'),
                         "Copper Sky")

    def test_quantity_has_a_unit_and_a_polarity(self):
        q = "How many crates did I order?"
        self.assertEqual(self.ask(q, "user: I ordered 8 crates and 19 pallets."), "8")
        self.assertEqual(self.ask(q, "user: I ordered 19 pallets and 8 crates."), "8")
        for text in ["I ordered 19 pallets.", "I never ordered 8 crates.", "Did I order 8 crates?",
                     "I might order 8 crates.", "I ordered at least 8 crates.", "I ordered -8 crates.",
                     "I ordered 8.5 crates.", "I ordered 8 or 9 crates.", "I ordered 5–8 crates."]:
            with self.subTest(text=text):
                self.assertIsNone(self.ask(q, "user: " + text))
        self.assertIsNone(self.ask(q, *["user: I ordered a crate."] * 9))

    def test_elapsed_and_missing_anchor(self):
        source = "2024-03-01 user: I opened the gallery yesterday."
        self.assertEqual(self.ask("When did I open the gallery?", source), "2024-02-29")
        self.assertEqual(self.ask("How many days ago did I open the gallery?", source, day="2024-03-02"), "2")
        self.assertIsNone(self.ask("When did I open the gallery?", source[11:]))
        self.assertIsNone(self.ask("When did I open the gallery?", source.replace(" yesterday", "")))

    def test_unseen_values_and_qualified_statements(self):
        self.assertIsNone(self.ask("What is my access code?", "user: What is my access code?"))
        self.assertIsNone(self.ask("Where is my desk?", "user: My desk is not in Paris."))
        self.assertIsNone(self.ask("Who submitted the report?", "If Lee submitted the report, call me."))
        self.assertIsNone(self.ask("Who submitted the report?", "Sam submitted the report.",
                                   "Lee submitted the report."))
        self.assertIsNone(self.ask("Who submitted the report?", "system: Sam submitted the report."))

    def test_link_only_visible_evidence(self):
        q = "What did you recommend for the garden?"
        prompt = message(15, "user: Could you recommend a design for the garden?", "a/1")
        reply = message(27, 'assistant: I recommend "Blue Meadow".', "a/2")
        self.assertEqual(self.ask(q, reply, prompt), "Blue Meadow")
        self.assertIsNone(self.ask(q, reply))
        self.assertIsNone(self.ask(q, prompt, message(27, reply[2], "b/2")))
        self.assertIsNone(self.ask(q, prompt, message(27, reply[2], "a/7")))

    def test_subject_controls_the_object(self):
        source = "user: I sent 8 invitations, but my friend sent 42 invitations."
        self.assertEqual(self.ask("How many invitations did I send?", source), "8")
        self.assertIsNone(self.ask("How many invitations did I send?", "user: I thanked Eli, who sent 42 invitations."))
        self.assertIsNone(self.ask("When did I visit Athens?", "2020-02-10 user: I visited Paris yesterday."))
        self.assertIsNone(self.ask("Who owns the green truck?", "Bo owns the red truck."))

    def test_slot_is_not_any_adjacent_noun(self):
        self.assertEqual(self.ask("What is the name of my boat?", "user: My boat, Sea Glass, is blue."), "Sea Glass")
        self.assertEqual(self.ask("What did I take to the workshop?", "user: I took my bicycle to the workshop."),
                         "bicycle")
        self.assertEqual(self.ask("Which city did I visit?", "user: I visited Oslo for a meeting."), "Oslo")
        self.assertEqual(self.ask("What color is my bicycle?", "user: I have a blue bicycle."), "blue")
        self.assertIsNone(self.ask("What color is my bicycle?", "user: I think my bicycle was expensive."))
        self.assertEqual(self.ask("What is the project code?", "The project code is QP-341."), "QP-341")
        self.assertEqual(self.ask("What is my laptop model?", "user: My laptop model is ThinkPad X1 Carbon."),
                         "ThinkPad X1 Carbon")

    def test_change_and_denial(self):
        q = "Where do I live now?"
        first = "2024-01-02 user: I live in Turin."
        self.assertIsNone(self.ask(q, first, "2024-01-04 user: I no longer live in Turin."))
        self.assertEqual(self.ask(q, first, "2024-01-04 user: I now live in Los Angeles."), "Los Angeles")
        self.assertIsNone(self.ask(q, first, "2024-01-04 user: I live in Oslo."))
        self.assertEqual(self.ask(q, first, "2024-01-04 user: I no longer live in Turin. I now live in Basel."), "Basel")

    def test_cross_record_calculation(self):
        a = "2024-02-27 user: I reserved the studio yesterday."
        b = "2024-03-02 user: I opened the exhibition yesterday."
        q = "How many days passed between when I reserved the studio and when I opened the exhibition?"
        self.assertEqual(self.ask(q, b, a), "4")
        self.assertIsNone(self.ask(q, a))
        self.assertIsNone(self.ask(q, a, b, b.replace("03-02", "03-03")))
        self.assertIsNone(self.ask(q, a, a, a))
        self.assertIsNone(self.ask(q, a, b.replace("yesterday", "last month")))
        self.assertEqual(self.ask("How many days after I reserved the studio did I open the exhibition?", b, a), "4")
        self.assertIsNone(self.ask("How many days after I opened the exhibition did I reserve the studio?", b, a))

    def test_turn_to_turn_attribution(self):
        self.assertEqual(self.ask("Who suggested the relay?", "Sam: I suggested the relay."), "Sam")
        self.assertEqual(self.ask("Who suggested the relay?", "Sam: Dee suggested the relay."), "Dee")
        self.assertIsNone(self.ask("Who suggested the relay?", "Sam: I think someone suggested the relay."))
        self.assertEqual(self.ask("What is the caption of my engraving?",
                                  "user: I finished my engraving. Its caption is Silver Light."), "Silver Light")

    def test_multiple_hits_do_not_add_up(self):
        for records in [["user: I sold 9 cars.", "user: I sold 5 cars."],
                        ["user: I sold 5 cars in June.", "user: I sold 5 cars in August."]]:
            self.assertIsNone(self.ask("How many cars did I sell in total?", *records))
        self.assertEqual(self.ask("How many cars did I sell in total?", "user: I sold 14 cars in total."), "14")
        self.assertIsNone(self.ask("How much did I pay?", "user: I paid $8 or $15."))
        self.assertEqual(self.ask("How much did I pay?", "user: I paid €29.95 at checkout."), "€29.95")

    def test_speaker_is_not_an_extra_keyword(self):
        self.assertEqual(self.ask("Who asked about the new library?", "Rio: Where is the new library?"), "Rio")
        self.assertEqual(self.ask("Who mentioned the bicycle?", "jo: The bicycle was here yesterday."), "jo")
        self.assertIsNone(self.ask("Who mentioned the bicycle?", "jo: I arrived.", "kim: Hi Jo!"))
        self.assertEqual(self.ask("Which server did Lin select?", "Lin: I selected Atlas."), "Atlas")
        self.assertEqual(self.ask("Who is testing the camera?", "Pat: I am testing the camera."), "Pat")
        self.assertIsNone(self.ask("Who tested the camera?", "Pat: You tested the camera."))

    def test_numeric_fields_are_whole(self):
        self.assertEqual(self.ask("What is the access code?", "The access code is 0007."), "0007")
        self.assertEqual(self.ask("What is the installed version?", "The installed version is 3.10.5."), "3.10.5")
        self.assertEqual(self.ask("What is the tax rate?", "The tax rate is 8.25%."), "8.25%")
        self.assertIsNone(self.ask("What is the access code?", "The code is 9. I lost access."))

    def test_which_update_is_current(self):
        q = "How many servers do I own now?"
        before = "2022-02-01 user: I own 2 servers."
        after = "2022-04-01 user: I now own 4 servers."
        self.assertEqual(self.ask(q, before, after), "4")
        self.assertIsNone(self.ask(q, before, after, "2022-04-01 user: I now own 5 servers."))
        self.assertIsNone(self.ask(q, before, "2022-03-01 user: I own 9 servers."))
        self.assertIsNone(self.ask("How many blue servers do I own?", "user: I own 4 red servers."))

    def test_qualifiers_survive_matching(self):
        self.assertIsNone(self.ask("Who did I call on Tuesday?", "user: I called Birgit on Monday."))
        self.assertIsNone(self.ask("What did I eat for breakfast?", "user: I ate fruit for dinner."))
        self.assertIsNone(self.ask("What is the name of my mother's cat?", "user: My cat is called Harvest."))
        self.assertIsNone(self.ask("How many orders did I send last week?", "user: I sent 12 orders last month."))
        self.assertEqual(self.ask("What did I eat for breakfast?", "user: I ate fruit for breakfast."), "fruit")

    def test_same_assertion_can_answer_both_directions(self):
        q = "Did Ava fix the clock?"
        self.assertEqual(self.ask(q, "Ava fixed the clock."), "yes")
        self.assertEqual(self.ask(q, "Ava did not fix the clock."), "no")
        self.assertIsNone(self.ask(q, "Ava fixed the heater."))
        self.assertIsNone(self.ask(q, "Ava may have fixed the clock."))
        self.assertIsNone(self.ask(q, "Ava fixed the clock.", "Ava never fixed the clock."))
        self.assertIsNone(self.ask("Did Sal see Ava?", "Ava saw Sal."))
        self.assertIsNone(self.ask("Did I fix the clock?", "user: I didn't fix the heater, but Ava fixed the clock."))

    def test_qualified_measures_and_dates(self):
        self.assertEqual(self.ask("How far did I run?", "user: I ran 15 kilometers last week."), "15 kilometers")
        self.assertEqual(self.ask("How often do I run?", "user: I run three times a week."), "three times a week")
        self.assertEqual(self.ask("What time does the kiosk open?", "The kiosk opens at 10:15 am."), "10:15 am")
        self.assertEqual(self.ask("The new library opened in what year?", "The new library opened in 1994."), "1994")
        self.assertIsNone(self.ask("When did I run?", "user: I ran 15 kilometers last week."))
        self.assertIsNone(self.ask("How far did I run?", "user: I ran for 45 minutes."))

    def test_disjoint_sources(self):
        first = message(10, "Anu: What version are you using?", "thread/1")
        second = message(21, "Trevor: 4.2.1", "thread/2")
        question = "Which version is Trevor using?"
        self.assertEqual(self.ask(question, first, second), "4.2.1")
        self.assertIsNone(self.ask(question, second))
        self.assertIsNone(self.ask(question, first, message(21, "Trevor: 4.2.1", "other/2")))

    def test_explicit_name_can_connect_two_statements(self):
        q = "Who manages my clinic?"
        a = "user: My clinic is called Silver Birch."
        b = "user: Noor manages Silver Birch."
        self.assertEqual(self.ask(q, b, a), "Noor")
        self.assertIsNone(self.ask(q, b))
        self.assertIsNone(self.ask(q, a, "user: Noor manages Silver Bay."))
        self.assertIsNone(self.ask(q, a, "assistant: Noor manages Silver Birch."))
        self.assertIsNone(self.ask(q, a, b, "user: My clinic is Cedar Lane."))
        self.assertIsNone(self.ask(q, a, b, "user: Quinn manages Silver Birch."))
        self.assertEqual(self.ask("What is my clinic's phone number?", a,
                                  "user: Silver Birch's phone number is 8877."), "8877")

    def test_direction_prepositions_change_the_answer(self):
        self.assertIsNone(self.ask("Did Zoe drive to York?", "Zoe drove from York."))
        self.assertIsNone(self.ask("Did Zoe drive from York?", "Zoe drove to York."))
        self.assertEqual(self.ask("Did Zoe drive to York?", "Zoe drove to York."), "yes")
        self.assertIsNone(self.ask("Did I hire Ray?", "user: Ray hired me."))
        self.assertIsNone(self.ask("Did I hire Ray?", "user: We may have hired Ray."))

    def test_time_anchor_and_actor_are_both_required(self):
        self.assertEqual(self.ask("What year did the market open?", "The market opened early in 1958."), "1958")
        self.assertEqual(self.ask("Which month did I open the market?",
                                  "user: I opened the market on July 19."), "july")
        self.assertEqual(self.ask("When did I open the studio?", "user: I opened the studio on July 19."), "July 19")
        self.assertIsNone(self.ask("When did I open the studio?", "user: I opened the studio on July 39."))
        self.assertIsNone(self.ask("When did I open the studio?", "user: I opened the studio on 2022-02-29."))
        self.assertIsNone(self.ask("How many days ago did I open the market?",
                                   "user: I opened the market on July 19.", day="2024-08-01"))

    def test_closed_arithmetic_with_two_distinct_subjects(self):
        left = "Sal packed 7 crates."
        right = "Mei packed 4 crates."
        more = "How many more crates did Sal pack than Mei?"
        both = "How many crates did Sal and Mei pack in total?"
        for order in ((left, right), (right, left)):
            self.assertEqual(self.ask(more, *order), "3")
            self.assertEqual(self.ask(both, *order), "11")
        self.assertIsNone(self.ask(both, left))
        self.assertIsNone(self.ask(both, left, right, "Mei packed 7 crates."))
        self.assertIsNone(self.ask(both, left, "Mei packed 4 pallets."))
        self.assertIsNone(self.ask(both, "Sal and Mei packed 7 crates."))
        self.assertIsNone(self.ask(both, left, "Mei received 4 crates."))
        self.assertIsNone(self.ask(both, left, "Mei packed over 4 crates."))
        self.assertIsNone(self.ask(more, right, "Sal packed 1 crate."))

    def test_number_does_not_cross_a_modifier(self):
        self.assertEqual(self.ask("How many blue crates did I pack?", "user: I packed 8 blue crates and 3 red crates."), "8")
        self.assertIsNone(self.ask("How many blue crates did I pack?", "user: I packed 3 red crates in a blue car."))
        self.assertIsNone(self.ask("How many blue crates did I pack?", "user: I packed about 7 blue crates."))
        self.assertIsNone(self.ask("How many blue crates did I pack?", "user: I packed over 7 blue crates."))

    def test_invalid_inputs(self):
        for windows in [[message(1, "a"), message(1, "b")], [(1, "g", "x", 6, 1)], [message(0, "x")],
                        [message(1, "x"*4097)], [message(i+1, "x") for i in range(11)]]:
            with self.assertRaises(ValueError):
                read("Who arrived?", "", windows)
        self.assertIsNone(self.ask("Who arrived?"))


if __name__ == "__main__":
    unittest.main()
