"""Private Ledger AI - privacy-first local assistant for CPAs and bookkeepers.

Importing this package switches off every telemetry / phone-home switch we know
of in our dependencies *before* they are imported. Keep this import first.
"""

from private_ledger.privacy import apply_offline_env

apply_offline_env()

__version__ = "0.2.0"
