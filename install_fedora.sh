#!/bin/sh
set -e
cd "$(dirname "$0")"
sudo dnf install -y python3-pyside6 python3-mutagen
TARGET="$HOME/.local/share/mymusicplayer"
mkdir -p "$TARGET/lang" "$HOME/.local/share/applications"
cp player.py icon.png "$TARGET/"
cp lang/*.json "$TARGET/lang/"
mkdir -p "$TARGET/icons"
cp icons/*.ico "$TARGET/icons/"
cat > "$HOME/.local/share/applications/mymusicplayer.desktop" <<ENDE
[Desktop Entry]
Type=Application
Name=MyMusicPlayer
Exec=python3 "$TARGET/player.py" %F
MimeType=audio/mpeg;audio/flac;audio/ogg;audio/x-wav;audio/mp4;audio/aac;
Icon=$TARGET/icon.png
Categories=AudioVideo;Audio;Player;
ENDE
echo "Done: MyMusicPlayer is now in the application menu."
