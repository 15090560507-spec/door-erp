#!/usr/bin/env bash
# Routine updates for the existing Ubuntu + Docker Compose + doorbot installation.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
die() { echo "停止：$*" >&2; exit 1; }
docker_cmd() { sudo -n docker "$@"; }
dc() { docker_cmd compose "$@"; }
bot() { sudo -n -u doorbot "$@"; }
# A non-interactive sudo login skips the part of .bashrc that sets up Node.
# Run the CLI only as doorbot, with the same login files as a manual session.
bot_openclaw() {
    sudo -n -H -u doorbot /bin/bash -ilc '
        cd "$HOME" || exit 1
        if ! type -P openclaw >/dev/null; then
            export PATH="$HOME/.local/bin:$HOME/.npm-global/bin:$HOME/.local/share/pnpm:$HOME/.volta/bin:$PATH"
        fi
        cli=$(type -P openclaw) || {
            echo "doorbot 找不到 openclaw，请切换到 doorbot 后检查 command -v openclaw 和 command -v node" >&2
            exit 127
        }
        exec "$cli" "$@"
    ' door-erp "$@" </dev/null
}
reload_plugin() { bot_openclaw plugins reload door-weixin --wait; }

[[ $(id -un) == ubuntu && -f .env && -d data ]] || die "请用 ubuntu 在已有 ERP 项目运行"
[[ $(git branch --show-current) == feat/semicircle-handles-and-quote-form-improvements ]] || die "当前不是 ERP 发布分支"
git diff --quiet HEAD -- . ':(exclude)data' || die "服务器代码有本地修改，请先核对"
exec 9>>"$HOME/.door-erp-maintenance.lock"
flock -n 9 || die "已有更新或维护任务在运行"

# Re-enter after a fast-forward so a new updater never runs half old, half new.
fetch_release() {
    echo "检查 GitHub 更新..."
    git fetch -q origin
    local revision
    revision=$(git rev-parse '@{u}')
    git merge-base --is-ancestor HEAD "$revision" || die "分支无法快进，未覆盖本地版本"
    git diff --quiet HEAD "$revision" -- data '.env*' 'docker-compose*' deploy/nginx \
        || die "更新涉及数据或服务器配置，需要人工核对"
    git merge -q --ff-only "$revision"
    exec bash ./update.sh --local
}
case $#:$* in
    0:) fetch_release ;;
    1:--local) ;;
    *) die "用法：bash ~/door-erp/update.sh" ;;
esac

echo "准备更新 $(git rev-parse --short HEAD)"
dc config -q
[[ $(dc ps -q backend) == "$(docker_cmd inspect -f '{{.Id}}' door-backend)" &&
   $(dc ps -q frontend) == "$(docker_cmd inspect -f '{{.Id}}' door-frontend)" ]] \
    || die "当前目录与运行中的 ERP 不匹配"
[[ $(docker_cmd inspect -f '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}' door-backend) == "$PWD/data" ]] \
    || die "订单数据目录不匹配"
dc exec -T https-proxy nginx -t
plugin=/home/doorbot/.config/door-weixin/plugin
changes=()
for file in index.mjs package.json openclaw.plugin.json; do
    bot test -f "$plugin/$file" || die "未安装微信插件：$file"
    if ! bot cmp -s - "$plugin/$file" < "deploy/door-weixin/$file"; then
        bot test -r "$plugin/$file" || die "无法读取现有插件：$file"
        changes+=("$file")
    fi
done

if (( ${#changes[@]} )); then
    echo "检查微信插件更新环境..."
    bot_openclaw --version || die "OpenClaw 无法运行，未切换服务或替换插件"
    bot_openclaw gateway health >/dev/null || die "OpenClaw 网关未就绪，未切换服务或替换插件"
fi

# Keep the running images even when Compose replaces their latest tags.
for service in backend frontend; do
    current=$(docker_cmd inspect -f '{{.Image}}' "door-$service")
    docker_cmd image tag "$current" "door-erp-$service:previous"
done
echo "构建并离线检查新版（原服务继续运行）..."
dc build -q backend
dc build -q frontend
docker_cmd run --rm --network none -i door-erp-backend python - <<'PY'
import test_cad_sheet_jpg as sheet
sheet.test_sheet_chinese_labels_are_not_repeated_missing_glyphs()
sheet.test_sheet_cjk_strokes_do_not_fill_enclosed_spaces()
sheet.test_sheet_wipeout_masks_door_but_keeps_handle_detail()
sheet.test_sheet_jpg_uses_order_form_outer_frame()
print("汉字、拉手和图框检查通过")
PY

start_erp() {
    dc up -d --no-build --no-deps backend frontend || return 1
    for attempt in {1..25}; do
        if dc exec -T backend python -c '
import json, urllib.request as http
with http.urlopen("http://127.0.0.1:8000/api/health", timeout=3) as r:
    assert json.load(r)["status"] == "ok"
with http.urlopen("http://frontend:3000/", timeout=5) as r:
    assert r.status == 200' >/dev/null 2>&1; then
            dc exec -T https-proxy nginx -t && dc exec -T https-proxy nginx -s reload
            return $?
        fi
        sleep 2
    done
    return 1
}

backup=
rollback() {
    trap - EXIT
    echo "切换失败，尝试恢复原版本..." >&2
    if [[ -n $backup ]]; then
        for file in "${changes[@]}"; do
            bot cp -p "$backup/$file" "$plugin/$file"
        done
        reload_plugin || echo "微信插件重新加载失败，请检查" >&2
    fi
    for service in backend frontend; do
        docker_cmd image tag "door-erp-$service:previous" "door-erp-$service:latest"
    done
    start_erp && echo "已恢复原镜像" >&2 || echo "恢复失败，请检查 docker compose ps -a" >&2
    exit 1
}

echo "切换 ERP 并检查网页和接单接口..."
trap rollback EXIT
start_erp || die "新版服务未就绪"
# Verify the actual loopback route without printing or forwarding the token.
sleep 1
bot python3 - <<'PY'
import json, urllib.request as http
from pathlib import Path
token = Path("/home/doorbot/.config/door-weixin/token").read_text().strip()
body = json.dumps({"peer": "0"*64, "mid": "probe", "text": "接单状态"}).encode()
req = http.Request("http://127.0.0.1:18089/api/door-intake/weixin/message", data=body,
                   headers={"Authorization": "Bearer "+token, "Content-Type": "application/json"})
with http.build_opener(http.ProxyHandler({})).open(req, timeout=15) as r:
    assert "表单规则可用" in json.load(r)["reply"]
PY

if (( ${#changes[@]} )); then
    echo "同步微信插件..."
    stage=$(bot mktemp -d /home/doorbot/.config/door-weixin/backup.XXXXXXXX)
    for file in "${changes[@]}"; do
        bot cp -p "$plugin/$file" "$stage/$file"
        bot tee "$stage/$file.new" < "deploy/door-weixin/$file" >/dev/null
        bot cmp - "$stage/$file.new" < "deploy/door-weixin/$file"
    done
    backup=$stage
    for file in "${changes[@]}"; do
        bot mv "$stage/$file.new" "$plugin/$file"
    done
    reload_plugin
fi
trap - EXIT
dc exec -T backend python audit_cad_options.py || echo "历史款式检查未完成，请人工核对旧图。" >&2
echo "更新完成：$(git rev-parse --short HEAD)，可在微信发送「网址」和「菜单」检查链接。"
