#!/usr/bin/env python3
"""Contract-aware launcher for extras guard-finalize.

gatekeeper.py invokes this wrapper instead of extras.py directly so the shared
JSON Schema / legacy required-path rules are used by the final contract gate.
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import contract_rules
import extras

extras._contract_paths = contract_rules.required_paths

if __name__ == "__main__":
    sys.exit(extras.main())
