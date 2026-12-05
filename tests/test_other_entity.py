import unittest

from teresis.evidence import other_entity


class OtherEntityTests(unittest.TestCase):
    def test_same_thing_about_a_different_name(self):
        self.assertTrue(other_entity("Which port does the Falcon worker listen on?",
                                     "The Kestrel worker listens on port 6600."))
        self.assertTrue(other_entity("When is Bob's birthday?", "Alice's birthday is March 3."))
        self.assertTrue(other_entity("How many desks does the Tokyo office have?", "The Lisbon office has 12 desks."))

    def test_the_asked_name_is_present(self):
        self.assertFalse(other_entity("Which port does the Kestrel worker listen on?",
                                      "The Kestrel worker listens on port 6600."))
        self.assertFalse(other_entity("When is Bob's birthday?", "Alice and Bob share a birthday: Bob's is May 1."))

    def test_sentence_start_capitals_and_acronyms_are_not_names(self):
        # "Pager" opens a sentence, so it is not evidence of a different named thing.
        self.assertFalse(other_entity("Which database does the Falcon worker use?", "Pager database is on the worker."))
        self.assertFalse(other_entity("What does the API worker do?", "The Kestrel worker sends mail."))

    def test_no_name_in_the_question(self):
        self.assertFalse(other_entity("Which port does the worker listen on?", "The Kestrel worker listens on port 6600."))
        self.assertFalse(other_entity("Who is my accountant?", "My dentist is Dr. Okafor."))


if __name__ == "__main__":
    unittest.main()
