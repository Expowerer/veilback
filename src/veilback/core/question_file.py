"""Question sets as text, JSON or CSV: the pure parsing and writing behind «Завантажити питання» and «Експортувати
питання». Outside bytes -> (questions, errors). Any error means the caller saves nothing. A question is
{"text", "has_comment", "roles"}; the one answer scale is 1-5."""
import csv
import io
import json

ROLES = ("self", "manager", "peer", "report")
SCALE = "1-5"
MAX_QUESTIONS, MAX_TEXT = 60, 500  # the same limits as the setup form
MAX_BYTES = 128 * 1024  # a full set of 60 questions of 500 Cyrillic letters fits
MAX_ERRORS = 20
FIELDS = ("text", "scale", "comment", "roles")
_YES, _NO = {"yes", "так", "true", "1"}, {"no", "ні", "false", "0", ""}
TOO_BIG = f"Завеликий обсяг: до {MAX_BYTES // 1024} КБ."
TOO_MANY = f"Забагато питань: до {MAX_QUESTIONS}."
EMPTY = "Немає жодного питання."


def _text_error(text: str) -> str | None:
    if not text:
        return "порожнє питання."
    if len(text) > MAX_TEXT:
        return f"питання довше за {MAX_TEXT} символів."
    if any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 or 0xD800 <= ord(c) < 0xE000 for c in text):
        return "питання має службові символи."
    return None


def _roles(values) -> tuple[list[str] | None, str | None]:
    """An absent or empty role list means every role."""
    if values is None or values == []:
        return list(ROLES), None
    if not isinstance(values, list) or any(not isinstance(v, str) or v not in ROLES for v in values):
        return None, f"невідома роль: дозволені {', '.join(ROLES)}."
    return [r for r in ROLES if r in values], None


def _finish(items: list[dict], errors: list[str]) -> tuple[list[dict], list[str]]:
    if not items and not errors:
        errors = [EMPTY]
    if len(items) > MAX_QUESTIONS:
        errors = [TOO_MANY, *errors]
    return ([] if errors else items), errors[:MAX_ERRORS]


def parse_lines(raw: str) -> tuple[list[dict], list[str]]:
    """One question per line, blank lines skipped; every role, no comment field."""
    if len(raw.encode("utf-8", "replace")) > MAX_BYTES:
        return [], [TOO_BIG]
    items, errors = [], []
    for n, line in enumerate(raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        text = line.replace("\t", " ").strip()
        if not text:
            continue
        if error := _text_error(text):
            errors.append(f"Рядок {n}: {error}")
        items.append({"text": text, "has_comment": False, "roles": list(ROLES)})
    return _finish(items, errors)


def parse_json(raw: str) -> tuple[list[dict], list[str]]:
    """{"questions": [{"text": str, "scale": "1-5", "comment": bool, "roles": [..]}]}; only `text` is required."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return [], ["Це не JSON."]
    if not isinstance(data, dict) or set(data) != {"questions"} or not isinstance(data["questions"], list):
        return [], ['Очікується обʼєкт {"questions": [ ... ]}.']
    if len(data["questions"]) > MAX_QUESTIONS:
        return [], [TOO_MANY]
    items, errors = [], []
    for n, q in enumerate(data["questions"], 1):
        if not isinstance(q, dict) or not set(q) <= set(FIELDS):
            errors.append(f"Питання {n}: дозволені лише поля {', '.join(FIELDS)}.")
            continue
        text = q.get("text")
        text = text.strip() if isinstance(text, str) else ""
        comment = q.get("comment", False)
        roles, role_error = _roles(q.get("roles"))
        for error in (_text_error(text),
                      f"шкала лише {SCALE}." if q.get("scale", SCALE) != SCALE else None,
                      "comment має бути true або false." if not isinstance(comment, bool) else None,
                      role_error):
            if error:
                errors.append(f"Питання {n}: {error}")
        items.append({"text": text, "has_comment": comment is True, "roles": roles})
    return _finish(items, errors)


def parse_csv(raw: str) -> tuple[list[dict], list[str]]:
    """Header `text[,scale,comment,roles]`, separated by commas or semicolons; roles inside one cell are separated by
    spaces or `|`."""
    head = raw.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(raw, newline=""), delimiter=";" if ";" in head else ",", strict=True)
    items, errors = [], []
    try:
        names = [c.strip().lower() for c in next(reader, [])]
        if "text" not in names or len(set(names)) != len(names) or not set(names) <= set(FIELDS):
            return [], [f"Рядок 1: заголовок має містити text і, за потреби, {', '.join(FIELDS[1:])}."]
        for cells in reader:
            n = reader.line_num
            if not any(c.strip() for c in cells):
                continue
            if len(cells) != len(names):
                errors.append(f"Рядок {n}: кількість стовпців не збігається із заголовком.")
                continue
            row = {k: v.strip() for k, v in zip(names, cells)}
            comment = row.get("comment", "").lower()
            roles, role_error = _roles(row.get("roles", "").lower().replace("|", " ").split())
            for error in (_text_error(row["text"]),
                          f"шкала лише {SCALE}." if row.get("scale") not in (None, "", SCALE) else None,
                          "comment: так або ні." if comment not in _YES | _NO else None,
                          role_error):
                if error:
                    errors.append(f"Рядок {n}: {error}")
            items.append({"text": row["text"], "has_comment": comment in _YES, "roles": roles})
            if len(items) > MAX_QUESTIONS:
                return [], [TOO_MANY]
    except csv.Error:
        return [], [f"Рядок {reader.line_num}: зіпсований CSV."]
    return _finish(items, errors)


def parse_file(filename: str, data: bytes) -> tuple[list[dict], list[str]]:
    """An uploaded file, told by its extension; UTF-8 with or without a byte order mark."""
    if len(data) > MAX_BYTES:
        return [], [TOO_BIG]
    parser = {"json": parse_json, "csv": parse_csv}.get(filename.rpartition(".")[2].lower())
    if parser is None:
        return [], ["Потрібен файл .json або .csv."]
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], ["Файл має бути в кодуванні UTF-8."]
    return parser(raw)


def dump_json(questions: list[dict]) -> str:
    """The export: what `parse_json` reads back unchanged."""
    return json.dumps({"questions": [{"text": q["text"], "scale": SCALE, "comment": bool(q["has_comment"]),
                                      "roles": list(q["roles"])} for q in questions]}, ensure_ascii=False, indent=2)
