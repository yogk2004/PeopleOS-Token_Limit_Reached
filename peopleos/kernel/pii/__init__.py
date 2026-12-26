"""Deterministic PII recognisers for Indian identifiers.

These always run, with no model and no optional dependency, before any text reaches a model
or a log line. Presidio (optional) adds NER on top for stronger hardware profiles.
"""

from peopleos.kernel.pii.patterns import (  # noqa: F401
    PATTERNS,
    Match,
    find_pii,
    last4,
    mask_text,
    verhoeff_check_digit,
    verhoeff_valid,
)
