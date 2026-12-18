"""A scripted meeting, so you can try the window without a real call: start.bat --demo"""
from __future__ import annotations

import random
import threading

CHAIR, OPS = "Khalid Al-Harbi", "Sara Al-Qahtani"

# (seconds of silence before the line, speaker, name, text). {me} is replaced with your first name.
SCRIPT = [
    (2, "them", CHAIR, "Okay, let's get started. Thanks everyone for joining. Today we want to review the rollout plan for the new mobile ordering app."),
    (2, "them", CHAIR, "Sara from operations is with us, and {me} from the IT side."),
    (2, "me", "", "Thanks. Happy to give the technical update whenever you're ready."),
    (2, "them", OPS, "Great. So the pilot in the Riyadh region went live two weeks ago with forty sales reps."),
    (2, "them", OPS, "Feedback is mostly positive, but some reps said the app is slow when they sync orders at the end of the day."),
    (2, "them", CHAIR, "{me}, do you know what is causing the slow sync, and can we fix it before the full rollout?"),
    (6, "me", "", "We think it's the size of the product catalog download. We are testing a fix that only downloads the changes."),
    (2, "them", CHAIR, "Okay, good. And when would that fix be ready?"),
    (3, "them", OPS, "Because operations wants to start the rollout in the Eastern Province on the first of next month."),
    (6, "them", CHAIR, "طيب، بالنسبة للتدريب، هل جهزنا مواد التدريب للمندوبين؟"),
    (2, "them", OPS, "الشرائح جاهزة، لكن نحتاج فيديو قصير باللغة العربية."),
    (2, "them", CHAIR, "Also, the budget for the extra devices was approved, two hundred thousand riyals."),
    (3, "them", OPS, "One more thing. What happens if a rep loses the internet connection in the middle of an order? Do we lose the order?"),
    (7, "me", "", "No, orders are saved on the device and sent when the connection comes back."),
    (2, "them", CHAIR, "Good. Let's agree then: IT confirms the date for the sync fix by Thursday, and operations finishes the training video next week."),
    (2, "them", CHAIR, "Any other questions before we close?"),
]


class DemoMeeting:
    def __init__(self, app):
        self.app = app
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="demo", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        my_name = (self.app.settings["my_name"] or "").strip()
        me = my_name.split()[0] if my_name else "Alex"
        for pause, speaker, name, text in SCRIPT:
            if self._stop.wait(pause):
                return
            text = text.replace("{me}", me)
            name = name or my_name or "Alex"
            words = text.split()
            seconds = max(1.5, min(7.0, 0.28 * len(words)))
            steps = max(2, min(8, len(words) // 2))
            for i in range(1, steps + 1):  # "speak" the sentence: partial text plus a moving level meter
                self.app.on_level(speaker, random.uniform(-32, -16))
                self.app.on_partial(speaker, " ".join(words[: max(1, len(words) * i // steps)]), name)
                if self._stop.wait(seconds / steps):
                    return
            self.app.on_level(speaker, -120)
            is_arabic = any("؀" <= ch <= "ۿ" for ch in text)
            self.app.on_final(speaker, text, "ar-SA" if is_arabic else "en-US", name)
        self.app.hub.publish("notice", {"level": "info", "message": "Demo meeting finished. Try Summary, or ask a question below."})
