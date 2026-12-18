"""TEST-ONLY demo data of the team screen: the mock's "shared work" note of a nomination (no table holds it).
Fake text, never tied to a real person; the screen marks it with the chip "демо-дані"."""
COLLAB = ("проєкт «Портал клієнта»", "спільні релізи", "код-рев’ю", "підтримка клієнтського проєкту", "менторство")


def collab_note(index: int) -> str:
    return COLLAB[index % len(COLLAB)]
