#!/bin/bash
set -e

echo "=== Photo Processor Setup ==="
echo ""

# Homebrew
if ! command -v brew &>/dev/null; then
  if [ -f /opt/homebrew/bin/brew ]; then
    eval "$(/opt/homebrew/bin/brew shellenv)"
  else
    echo "Installing Homebrew..."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
    eval "$(/opt/homebrew/bin/brew shellenv)"
    echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
  fi
fi

# fswatch
if ! command -v fswatch &>/dev/null && [ ! -f /opt/homebrew/bin/fswatch ]; then
  echo "Installing fswatch..."
  brew install fswatch
fi

# Scripts
mkdir -p ~/scripts
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cp "$SCRIPT_DIR/resize-compress.sh" ~/scripts/
cp "$SCRIPT_DIR/watch-downloads.sh" ~/scripts/
cp "$SCRIPT_DIR/seo-name.sh"        ~/scripts/
chmod +x ~/scripts/resize-compress.sh ~/scripts/watch-downloads.sh ~/scripts/seo-name.sh

# PATH
if ! grep -q 'HOME/scripts' ~/.zshrc 2>/dev/null; then
  echo 'export PATH="$HOME/scripts:$PATH"' >> ~/.zshrc
fi

# API key
mkdir -p ~/.config/photoproc
CONFIG="$HOME/.config/photoproc/.env"
if grep -q "ANTHROPIC_API_KEY=sk-" "$CONFIG" 2>/dev/null; then
  echo "API key already configured."
else
  echo "Paste your Anthropic API key (from console.anthropic.com/api-keys):"
  read -r -s API_KEY
  echo "ANTHROPIC_API_KEY=$API_KEY" > "$CONFIG"
  chmod 600 "$CONFIG"
  echo "API key saved."
fi

# PhotoWatcher app bundle
mkdir -p ~/Applications/PhotoWatcher.app/Contents/MacOS
cat > ~/Applications/PhotoWatcher.app/Contents/MacOS/PhotoWatcher << 'APPEOF'
#!/bin/bash
exec /Users/jamescolgan/scripts/watch-downloads.sh
APPEOF
# Replace hardcoded home dir with actual user home
sed -i '' "s|/Users/jamescolgan|$HOME|g" ~/Applications/PhotoWatcher.app/Contents/MacOS/PhotoWatcher
chmod +x ~/Applications/PhotoWatcher.app/Contents/MacOS/PhotoWatcher

cat > ~/Applications/PhotoWatcher.app/Contents/Info.plist << 'PLISTEOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleExecutable</key>
  <string>PhotoWatcher</string>
  <key>CFBundleIdentifier</key>
  <string>com.photoproc.watcher</string>
  <key>CFBundleName</key>
  <string>PhotoWatcher</string>
  <key>CFBundleVersion</key>
  <string>1.0</string>
  <key>LSBackgroundOnly</key>
  <true/>
</dict>
</plist>
PLISTEOF

echo ""
echo "=== Setup complete ==="
echo ""
echo "Two manual steps required to finish:"
echo ""
echo "1. Grant Full Disk Access to PhotoWatcher:"
echo "   System Settings → Privacy & Security → Full Disk Access → +"
echo "   Press Cmd+Shift+G, type ~/Applications, select PhotoWatcher.app"
echo ""
echo "2. Add PhotoWatcher to Login Items (auto-start on login):"
echo "   System Settings → General → Login Items & Extensions → +"
echo "   Navigate to ~/Applications, select PhotoWatcher.app"
echo ""
echo "3. Start it now:"
echo "   open ~/Applications/PhotoWatcher.app"
echo ""
echo "Once running, any JPG dropped into ~/Downloads will be automatically"
echo "renamed, resized to 1856x1044, and compressed under 100KB."
echo "Output goes to ~/Downloads/processed/"
echo ""
echo "Logs: ~/.config/photoproc/watcher.log"
