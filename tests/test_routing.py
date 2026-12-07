"""Which model starts a turn (llm._looks_like_action): plain conversation
stays on the chat model, which is the quicker of the two to start talking."""
import unittest

from app import llm

CHAT = [
    "Hey, how's it going?",
    "Can you tell me a joke?",
    "Please just talk to me for a minute, I'm bored.",
    "What do you make of that?",
    "I finally finished my project.",
    "Would you say that's fair?",
    "Could you be any more smug?",
    "I like to read before bed.",
    "I spent all day at work.",
    "That's what I was saying earlier.",
    "Will you miss me?",
    "You make me laugh.",
    "*pats your head*",
    "",
]
JOBS = [
    "Open notepad",
    "Can you check my calendar?",
    "Please close that window.",
    "Yeah, make it bigger.",
    "What's the news today?",
    "Nova, play some music",
    "I want you to add a note about the dentist",
    "Could you just find my resume?",
    "Go ahead.",
    "Search for cheap flights",
    "Remind me in 20 minutes",
    "How much is NVDA?",
    "Stop the music",
    "Can you tell me about the State of Yemen?",
]


class RoutingTests(unittest.TestCase):
    def test_conversation_starts_on_the_chat_model(self):
        self.assertEqual([t for t in CHAT if llm._looks_like_action(t)], [])

    def test_a_job_starts_on_the_tool_model(self):
        self.assertEqual([t for t in JOBS if not llm._looks_like_action(t)], [])


if __name__ == '__main__':
    unittest.main()
