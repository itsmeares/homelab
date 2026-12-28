# Listing files
if command -v eza >/dev/null 2>&1; then
    alias ls='eza --group-directories-first'
    alias ll='eza -lah --group-directories-first'
    alias tree='eza --tree --group-directories-first'
fi

# Files with colors
if command -v batcat >/dev/null 2>&1; then
    alias bat='batcat --paging=never'
elif command -v bat >/dev/null 2>&1; then
    alias bat='bat --paging=never'
fi

# Docker
alias dps='docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"'
alias dstats='docker stats'
alias dimg='docker images'
alias dnet='docker network ls'

dlogs() {
    docker logs --tail 100 -f "$1"
}

dinspect() {
    docker inspect "$1" | jq
}

# System
alias ports='sudo ss -tulpn'
alias failed='systemctl --failed --no-pager'
alias disk='duf'
alias diskuse='ncdu'
alias mem='free -h'
alias temps='sensors'
alias reloadshell='source ~/.bashrc'

# Homelab folders
alias appdata='cd /DATA/AppData'
alias caddyconf='micro /DATA/homelab/system/caddy/Caddyfile'

# Smarter cd
if command -v zoxide >/dev/null 2>&1; then
    eval "$(zoxide init bash)"
fi

alias health='$HOME/.local/bin/homelab-health'

caddyapply() {
    local file=/DATA/homelab/system/caddy/Caddyfile

    echo "=== Formatting ==="
    caddy fmt --overwrite "$file" || return 1

    echo
    echo "=== Validating ==="
    caddy validate --envfile /etc/homelab.env --config "$file" || return 1

    echo
    echo "=== Reloading ==="
    sudo install -m 644 "$file" /etc/caddy/Caddyfile || return 1
    sudo systemctl reload caddy || return 1

    echo
    echo "Caddy: $(systemctl is-active caddy)"
}

coolify_compose() {
    sudo docker compose \
        --env-file /data/coolify/source/.env \
        -f /data/coolify/source/docker-compose.yml \
        -f /data/coolify/source/docker-compose.prod.yml \
        "$@"
}

alias coolifystatus='coolify_compose ps'
alias coolifystart='coolify_compose start'
alias coolifystop='coolify_compose stop'
alias coolifyrestart='coolify_compose restart'
alias coolifylogs='coolify_compose logs -f --tail=100'

# Open the terminal screens when I log in over SSH
if [[ $- == *i* && -n "${SSH_CONNECTION:-}" && -z "${TMUX:-}" ]]; then
    if ! tmux has-session -t main 2>/dev/null; then
        systemctl --user start tmux-main.service >/dev/null 2>&1 || true
    fi

    if tmux has-session -t main 2>/dev/null; then
        tmux attach-session -t main
    fi
fi
