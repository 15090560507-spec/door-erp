#!/usr/bin/env bash
# Run as the ERP project owner (ubuntu), never as the agent.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
[[ "$(id -u)" != 0 && "$(id -un)" != doorbot && -f .env && -w .env ]] || {
  echo "请用 ERP 项目所有者在已有 .env 的项目中运行。" >&2
  exit 1
}
id doorbot >/dev/null
sudo -v
if ! grep -Eq '^[[:space:]]*(export[[:space:]]+)?WEIXIN_INTAKE_TOKEN[[:space:]]*=' .env; then
  secret=$(openssl rand -hex 32)
  printf '\nWEIXIN_INTAKE_TOKEN=%s\n' "$secret" >> .env
fi
secret=$(sed -n 's/^WEIXIN_INTAKE_TOKEN=\([0-9a-f]\{64\}\)\r*$/\1/p' .env)
[[ "$secret" =~ ^[0-9a-f]{64}$ ]] || {
  echo "请检查 .env 中是否只有一行 WEIXIN_INTAKE_TOKEN，值为 64 位小写十六进制。" >&2
  exit 1
}
folder=/home/doorbot/.config/door-weixin
sudo -u doorbot mkdir -p "$folder/plugin"
sudo -u doorbot chmod 700 "$folder" "$folder/plugin"
printf '%s\n' "$secret" | sudo -u doorbot tee "$folder/token" >/dev/null
unset secret
sudo -u doorbot chmod 600 "$folder/token"
for name in index.mjs package.json openclaw.plugin.json; do
  sudo -u doorbot tee "$folder/plugin/$name" < "deploy/door-weixin/$name" >/dev/null
done
echo "微信插件和专用密钥已就绪。尚未重启服务或启用插件。"
