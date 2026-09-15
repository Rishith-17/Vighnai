"""Shared test helper: a block of speech long enough to clear the substance gate.

The strict evidence/completion gate requires a real amount of spoken content
before a session can be scored or completed (a lone "Hello" must not count).
Tests that exercise happy-path completion/scoring use this passage so they
represent a genuine multi-minute practice attempt.
"""

# ~260 words of natural speech — comfortably above the substance threshold.
LONG_SPEECH = (
    "Thanks for having me. I'd like to walk you through my background, a project "
    "I'm proud of, and what I learned along the way, because I think the reasoning "
    "matters as much as the result. I've spent the last few years building "
    "back-end services, mostly in Python, and I really enjoy the part of the work "
    "where a vague problem slowly turns into something concrete and reliable. The "
    "project I want to talk about started when we noticed our customers were "
    "dropping off during onboarding at a surprisingly high rate. Rather than guess, "
    "I sat down with the data and traced exactly where people were giving up, and "
    "it turned out the very first screen was asking for far too much at once. So I "
    "proposed a simpler two-step flow, sketched a couple of versions, and talked "
    "through the trade-offs with the team before we committed to anything. Once we "
    "agreed on a direction, I built a prototype, tested it with a handful of real "
    "users, and watched where they hesitated. That feedback changed a few of my "
    "assumptions, which is exactly why I wanted to test early instead of shipping "
    "blindly. When we finally rolled it out, completion improved noticeably and "
    "stayed stable over the following weeks, and I made sure to measure it properly "
    "so I could prove the impact rather than just claim it. Looking back, the "
    "biggest lesson for me was to slow down at the start, understand the real "
    "problem, and let the evidence guide the design instead of my first instinct. "
    "I'd approach the next challenge exactly the same patient way again."
)
