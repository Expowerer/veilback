"""The crypto label namespace of one deployment (split out as a standalone package).

Every domain-separation label is `<namespace>/v<N>/...` (HPKE info H2/K4/U5, the target commitment, the receipt T2).
The namespace is a per-deployment setting: the core default is `veilback`; a host overlay returns its own from
`protocol_namespace()` in its adapters module (see `wiring.protocol_namespace`). It is fixed once a cycle exists: the
database keeps a copy (`protocol_config`, migration 0044) that the receipt SQL reads and a trigger freezes, and every
process that touches ciphertext refuses to run when the two differ (`check_db`). Pure logic, no I/O."""
import re

DEFAULT_NAMESPACE = "veilback"
_VALID = re.compile(r"^[a-z0-9-]{3,40}$")


class ProtocolNamespaceError(RuntimeError):
    pass


def validate(value: str) -> str:
    if not isinstance(value, str) or not _VALID.fullmatch(value):
        raise ProtocolNamespaceError("the protocol namespace must match ^[a-z0-9-]{3,40}$")
    return value


def namespace() -> str:
    from veilback.core import wiring  # lazy: wiring imports this module for the default
    return validate(wiring.protocol_namespace())


def prefix(version: int) -> bytes:
    """`<namespace>/v<version>/` as bytes."""
    return f"{namespace()}/v{version}/".encode("ascii")


def check_db(conn) -> None:
    """Refuse when the database's namespace differs from the configured one. `conn` is any psycopg connection
    (tuple or dict rows)."""
    row = conn.execute("SELECT namespace FROM protocol_config").fetchone()
    in_db = row["namespace"] if isinstance(row, dict) else row[0] if row else None
    if in_db != namespace():
        raise ProtocolNamespaceError(
            f"the database protocol namespace ({in_db!r}) differs from the configured one ({namespace()!r})")
