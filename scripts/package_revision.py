"""Readable edition dates, independent of the numeric v1 signing identity."""
from datetime import date
import re


def label_parts(label):
    match = re.fullmatch(r"([0-9]{2})([0-9]{2})([0-9]{2})([a-z]{1,5})", label) if isinstance(label, str) else None
    if not match:
        raise ValueError("Use a date and edition letter such as 261203a.")
    year, month, day, letters = match.groups()
    return date(2000 + int(year), int(month), int(day)), letters


def next_letters(previous):
    digits = list(previous)
    while digits and digits[-1] == "z":
        digits.pop()
    if not digits:
        return "a" * (len(previous) + 1)
    digits[-1] = chr(ord(digits[-1]) + 1)
    return "".join(digits) + "a" * (len(previous) - len(digits))


def revision_fields(requested=None, previous=None, today=None):
    previous = previous or {}
    old = previous.get("revision", 0)
    old_label = previous.get("revisionLabel")
    if requested is not None and str(requested).isascii() and str(requested).isdecimal():
        number = int(requested)
        if number <= old or number > 2147483647:
            raise ValueError("Use a higher positive package revision.")
        if not old_label:
            return {"revision": number}
        if number != old + 1:
            raise ValueError("Advance one edition at a time for a dated package.")
        requested = None
    letters = next_letters(label_parts(old_label)[1]) if old_label else "a"
    label = str(requested) if requested is not None else (today or date.today()).strftime("%y%m%d") + letters
    made, actual = label_parts(label)
    if actual != letters or (old_label and made < label_parts(old_label)[0]):
        raise ValueError(f"Expected edition {letters}. Supply the previous package when rebuilding this routine.")
    return {"revision": old + 1, "revisionLabel": label}


def package_stem(value):
    return f"{value['program']}_{value['routine']}_{value.get('revisionLabel', value['revision'])}"
