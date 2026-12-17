cat <<'EOF' >~/.local/share/ai_agent/install.sh
#!/usr/bin/env bash
set -e

TARGET_DIR="$HOME/.local/share/ai_agent"
mkdir -p "$TARGET_DIR/data"

cp -f index.html server.py "$TARGET_DIR/"
chmod +x "$TARGET_DIR/server.py"

# Если используется fish — добавляем функцию local code
if command -v fish >/dev/null 2>&1; then
  mkdir -p "$HOME/.config/fish/functions"
  cat << 'FISH' > "$HOME/.config/fish/functions/local.fish"
function local
    if test "$argv[1]" = "code"
        fish -c "sleep 0.6; xdg-open http://127.0.0.1:8080 >/dev/null 2>&1" &
        python3 ~/.local/share/ai_agent/server.py
    else
        echo "Использование: local code"
    end
end
FISH
fi

echo "Local Code установлен! Запустите командой: local code (или python3 ~/.local/share/ai_agent/server.py)"
EOF
chmod +x ~/.local/share/ai_agent/install.sh
