#!/bin/sh
# Build the source edition, then let the app handle account setup.
set -eu
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(sys.version_info < (3,11))' || ! xcode-select -p >/dev/null 2>&1; then
    echo 'This source checkout needs Python 3.11+ and Xcode Command Line Tools.'
    echo 'Download the ready-to-use Mac app from the release page instead.'
    open 'https://github.com/drinkbakesale/token-usage-gauges/releases/latest'
    exit 1
fi
echo 'Building Gauge Widget. The setup window will open when it is ready…'
python3 setup_widget.py
open "$HOME/Applications/Gauge Widget.app" --args --setup
