"""Ballot issuance (RULES B2, B6, B7, B8, D1). The issuance row and the signature happen in ONE transaction; the row
holds who/which reviewee x role and the SHA-256 of the blinded message (B8), never the message itself or the signature,
and nothing here logs the blinded value. B7: the signature is made under the key derived for the metadata
cycle | reviewee | role of THIS reviewer's row, so a ballot can't be aimed at anyone else."""
import base64
import binascii
import hashlib
import hmac

from psycopg import errors

from veilback.web import repo_web
from veilback.core.blind_ballot import BallotError, ballot_info
from veilback.core.role_keys import sign_blinded

MAX_BODY_CHARS = 4096  # base64 of a 4096-bit blinded message is ~684 chars


class NotAllowed(Exception):
    """Not the participant reviewer of a launched, approved row (or no key for the role)."""


class AlreadyIssued(Exception):
    """D1: this reviewer already got a ballot for this reviewee x role (for a different blinded message)."""


class BadMessage(Exception):
    pass


def issue_ballot(conn, master_key, cycle_id, reviewer, reviewee, role, blinded_b64, repo=repo_web) -> str:
    """Returns the base64 blind signature. The claim and the signature are one transaction, so a malformed
    message leaves no issuance row behind. B8: the same blinded message for an existing row gets the same
    signature again (RSA signing is deterministic), so a lost response can be retried; another one is refused (D1)."""
    if len(blinded_b64) > MAX_BODY_CHARS:
        raise BadMessage()
    try:
        blinded = base64.b64decode(blinded_b64, validate=True)
    except (binascii.Error, ValueError):
        raise BadMessage() from None
    digest = hashlib.sha256(blinded).digest()
    try:
        with conn.transaction():
            key = repo.get_signing_key(conn, cycle_id, role)
            if key is None:
                raise NotAllowed()
            row = repo.find_issuance(conn, cycle_id, reviewer, reviewee, role)
            if row is None:
                stored = repo.claim_issuance(conn, cycle_id, reviewer, reviewee, role, digest)
                if stored is None:
                    raise NotAllowed()
            elif row["blinded_hash"] is None or not hmac.compare_digest(bytes(row["blinded_hash"]), digest):
                raise AlreadyIssued()
            else:
                stored = row["reviewee"]
            try:
                sig = sign_blinded(
                    key["sign_private_key_enc"], master_key, blinded, ballot_info(str(cycle_id), stored, role))
            except BallotError:
                raise BadMessage() from None
    except errors.UniqueViolation:  # D1: the transaction is rolled back, nothing was signed
        raise AlreadyIssued() from None
    return base64.b64encode(sig).decode("ascii")
