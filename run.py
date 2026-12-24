#!/usr/bin/env python3
"""Start harbor. See README.md, or: python run.py --help"""
import sys

if sys.version_info < (3, 11):
    sys.exit("harbor needs Python 3.11 or newer, this is %s" % sys.version.split()[0])
from harbor.app import main

sys.exit(main())
