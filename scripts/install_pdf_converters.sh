#!/usr/bin/env bash
# scripts/install_pdf_converters.sh — 安装或升级 PDF 转换器（llmw-docmind / llmw-docling），独立于 install.sh。
set -uo pipefail

repo_root="$(cd "$(dirname "$0")/.." && pwd)"
reinstall=0
targets=()

usage() {
  echo "用法: $0 [docmind] [docling] [--reinstall]"
  echo "  不带参数只安装或升级 docmind；传 docling 才处理 docling；--reinstall 强制完整重装"
}

for arg in "$@"; do
  case "$arg" in
    --reinstall) reinstall=1 ;;
    -h|--help) usage; exit 0 ;;
    docmind|docling) targets+=("$arg") ;;
    *) echo "未知参数: $arg" >&2; usage >&2; exit 2 ;;
  esac
done
if [ "${#targets[@]}" -eq 0 ]; then
  targets=(docmind)
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "未找到 uv（https://docs.astral.sh/uv/），无法安装转换器" >&2
  exit 1
fi
if ! tool_list_output="$(uv tool list)"; then
  echo "读取已安装转换器列表失败" >&2
  exit 1
fi

tool_installed() {
  awk '{print $1}' <<<"$tool_list_output" | grep -qxF "$1"
}

install_or_sync_local_tool() {
  local name="$1"
  local path="$2"
  if tool_installed "$name"; then
    echo "同步 ${name}（${path}）..."
  else
    echo "安装 ${name}（${path}）..."
  fi
  uv tool install --python 3.12 --reinstall "$path"
}

install_or_upgrade_docling() {
  if tool_installed docling; then
    if [ "$reinstall" -eq 1 ]; then
      echo "重装 docling..."
      uv tool install --python 3.12 --reinstall docling || return 1
    else
      echo "检查并升级 docling..."
      uv tool upgrade --python 3.12 docling || return 1
    fi
  else
    echo "安装 docling..."
    uv tool install --python 3.12 docling || return 1
  fi
  install_or_sync_local_tool llmw-docling "$repo_root/tools/docling"
}

failed=0
for target in "${targets[@]}"; do
  case "$target" in
    docmind) install_or_sync_local_tool llmw-docmind "$repo_root/tools/docmind" || failed=1 ;;
    docling) install_or_upgrade_docling || failed=1 ;;
  esac
done

if [ "$failed" -ne 0 ]; then
  echo "部分转换器安装或升级失败；修复上方错误后重跑 $0" >&2
  exit 1
fi
echo "转换器安装或升级完成。若命令不在 PATH 中，请确认 ~/.local/bin 已加入 PATH。"
