"""Phase-split rebuild stages (P31-G).

The orchestration layer stays in :mod:`itpeasy.backend.file.rebuild`;
this package holds the mechanical stages it calls.  No module here
imports the orchestration module, so the dependency direction stays
acyclic.
"""
