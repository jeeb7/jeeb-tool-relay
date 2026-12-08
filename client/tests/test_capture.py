import unittest

from chatrelay.capture import ChatCapture


def run(events, clock=None):
    c = ChatCapture(clock=clock) if clock else ChatCapture()
    out = []
    for ev in events:
        r = c.feed(ev)
        if r:
            out.append(r)
    return out


SLASH = ("slash", "/")


def typed(text):
    return [("char", ch) for ch in text]


class CaptureTests(unittest.TestCase):
    def test_slash_then_enter_sends(self):
        self.assertEqual(run([SLASH, *typed("hey there"), ("enter",)]), ["hey there"])

    def test_typing_without_opening_chat_is_ignored(self):
        self.assertEqual(run([*typed("wasd wasd"), ("enter",)]), [])

    def test_escape_cancels(self):
        self.assertEqual(run([SLASH, *typed("oops"), ("esc",), ("enter",)]), [])

    def test_backspace(self):
        self.assertEqual(run([SLASH, *typed("helo"), ("backspace",), *typed("lo"), ("enter",)]), ["hello"])

    def test_word_backspace(self):
        self.assertEqual(run([SLASH, *typed("hi there  "), ("word_backspace",), *typed("you"), ("enter",)]), ["hi you"])

    def test_commands_not_sent(self):
        self.assertEqual(run([SLASH, *typed("/e dance"), ("enter",)]), [])

    def test_cancel_drops_message(self):
        self.assertEqual(run([SLASH, *typed("half"), ("cancel",), *typed("more"), ("enter",)]), [])

    def test_blank_not_sent(self):
        self.assertEqual(run([SLASH, *typed("   "), ("enter",)]), [])

    def test_slash_inside_message_kept(self):
        self.assertEqual(run([SLASH, *typed("and/or"), ("enter",)]), ["and/or"])

    def test_two_messages(self):
        self.assertEqual(run([SLASH, *typed("one"), ("enter",), SLASH, *typed("two"), ("enter",)]), ["one", "two"])

    def test_slash_character_from_other_key_does_not_open_chat(self):
        # e.g. keypad / or a layout where / is Shift+7: Roblox doesn't open chat, so neither do we
        self.assertEqual(run([("char", "/"), *typed("wasd"), ("enter",)]), [])

    def test_slash_key_inside_message_types_a_slash(self):
        self.assertEqual(run([SLASH, *typed("a"), SLASH, *typed("b"), ("enter",)]), ["a/b"])

    def test_slash_key_on_german_layout_opens_chat_and_types_its_own_character(self):
        # On a German Mac the key in the US "/" position types "-"; "/" itself is Shift+7 (a plain char).
        self.assertEqual(run([("slash", "-"), *typed("hi"), ("slash", "-"), *typed("ho"), ("enter",)]), ["hi-ho"])

    def test_command_typed_on_other_layout_not_sent(self):
        self.assertEqual(run([("slash", "-"), ("char", "/"), *typed("e dance"), ("enter",)]), [])

    def test_slash_event_without_text_still_works(self):
        self.assertEqual(run([("slash",), *typed("a"), ("slash",), *typed("b"), ("enter",)]), ["a/b"])

    def test_idle_chat_box_resets(self):
        t = [0.0]
        events = [SLASH, *typed("old")]
        c = ChatCapture(clock=lambda: t[0])
        for ev in events:
            c.feed(ev)
        t[0] = 120.0  # two minutes later, still "open"
        out = [c.feed(ev) for ev in [*typed("wasd"), ("enter",)]]
        self.assertEqual([o for o in out if o], [])

    def test_emoji_counts_as_one_character(self):
        out = run([SLASH, *typed("x" * 199), ("char", "😀"), ("char", "y"), ("enter",)])
        self.assertEqual(out[0], "x" * 199 + "😀")

    def test_length_capped(self):
        out = run([SLASH, *typed("x" * 300), ("enter",)])
        self.assertEqual(len(out[0]), 200)


if __name__ == "__main__":
    unittest.main()
