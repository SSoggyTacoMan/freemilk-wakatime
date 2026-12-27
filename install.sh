#!/bin/sh
set -eu

home="${HOME}"
dest="${home}/.wakatime"
here="$(cd "$(dirname "$0")" && pwd)"

mkdir -p "$dest"
cp "$here/freemilk-wakatime.py" "$dest/freemilk-wakatime.py"
chmod +x "$dest/freemilk-wakatime.py"

plist_dir="${home}/Library/LaunchAgents"
plist="${plist_dir}/com.freemilk.wakatime.plist"
mkdir -p "$plist_dir"

cat > "$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.freemilk.wakatime</string>
    <key>ProgramArguments</key>
    <array>
        <string>/usr/bin/python3</string>
        <string>${dest}/freemilk-wakatime.py</string>
    </array>
    <key>StartInterval</key>
    <integer>30</integer>
    <key>RunAtLoad</key>
    <true/>
    <key>StandardOutPath</key>
    <string>${dest}/freemilk-wakatime.out</string>
    <key>StandardErrorPath</key>
    <string>${dest}/freemilk-wakatime.err</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/com.freemilk.wakatime" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Installed com.freemilk.wakatime"
