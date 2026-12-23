"""Question sets as text, JSON or CSV: the pure parsing and writing behind «Завантажити питання» and «Експортувати
питання». Outside bytes -> (questions, errors). Any error means the caller saves nothing. A question is
{"text", "has_comment", "roles"} plus, only when set, the optional texts of EXTRA_TEXTS, `required: True` and
`scored: False` (an open question: words only). The one answer scale is 1-5; an open question has none (JSON `null`, CSV `open`)."""
import csv
import io
import json

from veilback.i18n import tr

ROLES = ("self", "manager", "peer", "report")
SCALE = "1-5"
MAX_QUESTIONS, MAX_TEXT = 60, 500  # the same limits as the setup form
MAX_BYTES = 128 * 1024  # a full set of 60 questions of 500 Cyrillic letters fits
MAX_ERRORS = 20
EXTRA_TEXTS = {"title": 100, "note": MAX_TEXT, "text_self": MAX_TEXT, "text_manager": MAX_TEXT, "text_report": MAX_TEXT, "competency": 100}
FIELDS = ("text", "scale", "comment", "roles", *EXTRA_TEXTS, "required")
OPEN = "open"  # the scale of an open question in a CSV cell
_YES, _NO = {"yes", "так", "true", "1"}, {"no", "ні", "false", "0", ""}
TOO_BIG = "Завеликий обсяг: до {kb} КБ."
TOO_MANY = "Забагато питань: до {n}."
EMPTY = "Немає жодного питання."


def _too_big() -> str:
    return tr(TOO_BIG, kb=MAX_BYTES // 1024)


def _too_many() -> str:
    return tr(TOO_MANY, n=MAX_QUESTIONS)


def _control(text: str) -> bool:
    return any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 or 0xD800 <= ord(c) < 0xE000 for c in text)


def _extras(source: dict) -> tuple[dict, list[str]]:
    """The optional texts of one question; an empty or absent one is left out."""
    out, errors = {}, []
    for key, limit in EXTRA_TEXTS.items():
        value = source.get(key)
        if value is None:
            continue
        if not isinstance(value, str):
            errors.append(tr("{key} має бути текстом.", key=key))
        elif len(value.strip()) > limit:
            errors.append(tr("{key}: до {limit} символів.", key=key, limit=limit))
        elif _control(value.strip()):
            errors.append(tr("{key} має службові символи.", key=key))
        elif value.strip():
            out[key] = value.strip()
    return out, errors


def _item(text: str, comment: bool, roles, extras: dict, is_open: bool, required: bool) -> dict:
    item = {"text": text, "has_comment": comment or is_open, "roles": roles, **extras}
    if required:
        item["required"] = True
    return {**item, "scored": False} if is_open else item


def _text_error(text: str) -> str | None:
    if not text:
        return tr("порожнє питання.")
    if len(text) > MAX_TEXT:
        return tr("питання довше за {n} символів.", n=MAX_TEXT)
    if _control(text):
        return tr("питання має службові символи.")
    return None


def _roles(values) -> tuple[list[str] | None, str | None]:
    """An absent or empty role list means every role."""
    if values is None or values == []:
        return list(ROLES), None
    if not isinstance(values, list) or any(not isinstance(v, str) or v not in ROLES for v in values):
        return None, tr("невідома роль: дозволені {roles}.", roles=", ".join(ROLES))
    return [r for r in ROLES if r in values], None


def _finish(items: list[dict], errors: list[str]) -> tuple[list[dict], list[str]]:
    if not items and not errors:
        errors = [tr(EMPTY)]
    if len(items) > MAX_QUESTIONS:
        errors = [_too_many(), *errors]
    return ([] if errors else items), errors[:MAX_ERRORS]


def parse_lines(raw: str) -> tuple[list[dict], list[str]]:
    """One question per line, blank lines skipped; every role, no comment field."""
    if len(raw.encode("utf-8", "replace")) > MAX_BYTES:
        return [], [_too_big()]
    items, errors = [], []
    for n, line in enumerate(raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 1):
        text = line.replace("\t", " ").strip()
        if not text:
            continue
        if error := _text_error(text):
            errors.append(tr("Рядок {n}: {error}", n=n, error=error))
        items.append({"text": text, "has_comment": False, "roles": list(ROLES)})
    return _finish(items, errors)


def parse_json(raw: str) -> tuple[list[dict], list[str]]:
    """{"questions": [{"text": str, "scale": "1-5" | null, "comment": bool, "roles": [..], "title": str, ...}]}; only
    `text` is required. `null` as the scale = an open question."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return [], [tr("Це не JSON.")]
    if not isinstance(data, dict) or set(data) != {"questions"} or not isinstance(data["questions"], list):
        return [], [tr('Очікується обʼєкт {"questions": [ ... ]}.')]
    if len(data["questions"]) > MAX_QUESTIONS:
        return [], [_too_many()]
    items, errors = [], []
    for n, q in enumerate(data["questions"], 1):
        if not isinstance(q, dict) or not set(q) <= set(FIELDS):
            errors.append(tr("Питання {n}: дозволені лише поля {fields}.", n=n, fields=", ".join(FIELDS)))
            continue
        text = q.get("text")
        text = text.strip() if isinstance(text, str) else ""
        comment = q.get("comment", False)
        roles, role_error = _roles(q.get("roles"))
        is_open = "scale" in q and q["scale"] is None
        extras, extra_errors = _extras(q)
        required = q.get("required", False)
        for error in (_text_error(text),
                      tr("шкала лише {scale}.", scale=SCALE) if not is_open and q.get("scale", SCALE) != SCALE else None,
                      tr("comment має бути true або false.") if not isinstance(comment, bool) else None,
                      tr("required має бути true або false.") if not isinstance(required, bool) else None,
                      role_error, *extra_errors):
            if error:
                errors.append(tr("Питання {n}: {error}", n=n, error=error))
        items.append(_item(text, comment is True, roles, extras, is_open, required is True))
    return _finish(items, errors)


def parse_csv(raw: str) -> tuple[list[dict], list[str]]:
    """Header: `text` and any other of FIELDS, separated by commas or semicolons; roles inside one cell are separated by
    spaces or `|`."""
    head = raw.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(raw, newline=""), delimiter=";" if ";" in head else ",", strict=True)
    items, errors = [], []
    try:
        names = [c.strip().lower() for c in next(reader, [])]
        if "text" not in names or len(set(names)) != len(names) or not set(names) <= set(FIELDS):
            return [], [tr("Рядок 1: заголовок має містити text і, за потреби, {fields}.", fields=", ".join(FIELDS[1:]))]
        for cells in reader:
            n = reader.line_num
            if not any(c.strip() for c in cells):
                continue
            if len(cells) != len(names):
                errors.append(tr("Рядок {n}: кількість стовпців не збігається із заголовком.", n=n))
                continue
            row = {k: v.strip() for k, v in zip(names, cells)}
            comment = row.get("comment", "").lower()
            roles, role_error = _roles(row.get("roles", "").lower().replace("|", " ").split())
            is_open = row.get("scale", "").lower() == OPEN
            extras, extra_errors = _extras(row)
            required = row.get("required", "").lower()
            for error in (_text_error(row["text"]),
                          tr("scale: {scale} або {open}.", scale=SCALE, open=OPEN) if not is_open and row.get("scale") not in (None, "", SCALE) else None,
                          tr("comment: так або ні.") if comment not in _YES | _NO else None,
                          tr("required: так або ні.") if required not in _YES | _NO else None,
                          role_error, *extra_errors):
                if error:
                    errors.append(tr("Рядок {n}: {error}", n=n, error=error))
            items.append(_item(row["text"], comment in _YES, roles, extras, is_open, required in _YES))
            if len(items) > MAX_QUESTIONS:
                return [], [_too_many()]
    except csv.Error:
        return [], [tr("Рядок {n}: зіпсований CSV.", n=reader.line_num)]
    return _finish(items, errors)


def parse_file(filename: str, data: bytes) -> tuple[list[dict], list[str]]:
    """An uploaded file, told by its extension; UTF-8 with or without a byte order mark."""
    if len(data) > MAX_BYTES:
        return [], [_too_big()]
    parser = {"json": parse_json, "csv": parse_csv}.get(filename.rpartition(".")[2].lower())
    if parser is None:
        return [], [tr("Потрібен файл .json або .csv.")]
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], [tr("Файл має бути в кодуванні UTF-8.")]
    return parser(raw)


def dump_json(questions: list[dict]) -> str:
    """The export: what `parse_json` reads back unchanged."""
    return json.dumps({"questions": [
        {"text": q["text"], "scale": SCALE if q.get("scored", True) else None, "comment": bool(q["has_comment"]),
         "roles": list(q["roles"]), **{k: q[k] for k in EXTRA_TEXTS if q.get(k)},
         **({"required": True} if q.get("required") else {})} for q in questions]},
        ensure_ascii=False, indent=2)
