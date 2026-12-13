"""Predict an empty custom class from just this edition. No library edits or borrowed recordings."""

from collections import defaultdict
from itertools import groupby

from delivery_policy import class_slot_recordings


def options(slot, songs, minutes):
    numbers = slot["sectionNumbers"]
    codes = slot.get("sectionCodes")
    consecutive = slot.get("selectionMode") == "consecutive"
    choices = defaultdict(dict)
    for group in class_slot_recordings(slot, songs):
        for index in group:
            song = songs[index]
            code = song["section"]
            number = int(code[1:].rstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))
            suffix = code[len(str(number)) + 1:]
            if suffix and not (codes or consecutive):
                continue
            key = number, song.get("classDurationMinutes"), song["variant"] != "standard"
            choices[key].setdefault(suffix, []).append(index + 1)
    for (number, edition, alternative), parts in choices.items():
        rank = (alternative != (slot.get("variantPreference") == "alternative"),
                0 if edition == minutes else 1 if edition is None else 2, numbers.index(number))
        if not consecutive:
            for indexes in parts.values():
                for position in indexes:
                    yield rank, (position,)
        elif codes:
            # All parts must come from one recording edition, in printed order.
            required = [parts.get(code[len(str(number)) + 1:], []) for code in codes]
            if all(len(items) == 1 for items in required):
                yield rank, tuple(items[0] for items in required)
        else:
            for position in parts.get("", ()):
                yield rank, (position,)
            letters = sorted(k for k in parts if k)
            if len(letters) > 1 and all(k == chr(65 + i) and len(parts[k]) == 1 for i, k in enumerate(letters)):
                yield rank, tuple(parts[k][0] for k in letters)


def relocate(automatic, singles, reserved):
    # Reassign only uniquely ranked single recordings. Keep linked segments together.
    paths = {}
    for pos, options in singles.items():
        paths[pos] = []
        for _, group in groupby((pair for pair in options if pair[1][0] not in reserved), key=lambda p: p[0]):
            group = list(group)
            if len(group) != 1:
                break
            paths[pos].append(group[0][1][0])

    def extend(pos, visited):
        for recording in paths[pos]:
            if recording in visited:
                continue
            visited.add(recording)
            if recording not in automatic or extend(automatic[recording], visited):
                automatic[recording] = pos
                return True
        return False

    for pos in singles:
        if pos not in automatic.values():
            extend(pos, set())


def custom_formats(templates, songs, observations):
    result = []
    for template in templates:
        slots = template["slots"]
        pool = {i: sorted(options(slot, songs, template["minutes"])) for i, slot in enumerate(slots)
                if not slot.get("isOptional")}
        picks, automatic, reserved, singles = {}, {}, set(), {}
        for i in sorted(pool, key=lambda pos: len(pool[pos])):
            independent = slots[i].get("selectionMode") != "consecutive"
            if independent:
                singles[i] = pool[i]
            free = [(rank, ids) for rank, ids in pool[i] if not (reserved | automatic.keys()).intersection(ids)]
            if free and (len(free) == 1 or free[0][0] != free[1][0]):
                positions = free[0][1]
                if independent:
                    automatic[positions[0]] = i
                else:
                    picks[i] = list(positions)
                    reserved.update(positions)
        if automatic and len(automatic) < len(singles):
            relocate(automatic, singles, reserved)
        picks.update({pos: [index] for index, pos in automatic.items()})
        rows = []
        for i, slot in enumerate(slots):
            codes = slot.get("sectionCodes") or [f"T{n}" for n in slot["sectionNumbers"]]
            label = slot.get("name") or "/".join(codes)
            missing = i in pool and i not in picks
            if missing:
                note = "有多个候选或录音已被占用" if pool[i] else "本套没有完整匹配"
                observations.append(f"{template['name']} · {label} 自建课表预计留空，{note}。核对课时、连段与手选范围。")
            rows.append({"name": label, "codes": codes, "positions": picks.get(i, []), "missing": missing,
                         "optional": i not in pool, "candidates": [list(ids) for _, ids in pool.get(i, [])]})
        result.append({"key": template["key"], "name": template["name"], "slots": rows})
    return result
