#!/bin/bash
# Also works on Linux.
cd "$(dirname "$0")" || exit 1
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
  echo "You need a newer Python. Install it from https://www.python.org/downloads/ and start this again."
  [ "$(uname)" = Darwin ] && open "https://www.python.org/downloads/"
else
  python3 start.py
fi
read -r -p "Press Enter to close..."
