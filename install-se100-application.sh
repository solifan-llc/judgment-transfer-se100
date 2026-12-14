#!/usr/bin/env bash
set -euo pipefail
umask 077
package="$(cd "$(dirname "$0")" && pwd -P)"
cd "$package"

files=()
while read -r checksum name; do
    if [[ ! "$checksum" =~ ^[a-f0-9]{64}$ || ! "$name" =~ ^[A-Za-z0-9._/-]+$ ||
          "$name" == /* || "/$name/" == *"/../"* || "/$name/" == *"/./"* ||
          ! -f "$name" || "$(realpath -e -- "$name")" != "$package/$name" ]]; then
        printf '%s\n' '配布物のファイル一覧が不正です。' >&2
        exit 1
    fi
    files+=("$name")
done < PACKAGE.sha256
if (( ! ${#files[@]} )) || ! sha256sum --check --strict --status PACKAGE.sha256; then
    printf '%s\n' '配布物の整合性を確認できませんでした。' >&2
    exit 1
fi

# Reconcile the runtime identity with the contents before publishing the app.
fingerprint="$(<CODE_HASH)"
if [[ ! "$fingerprint" =~ ^[a-f0-9]{64}$ ]] || ! cmp -s APP.sha256 SE100_RUNTIME.sha256 ||
   ! printf '%s  SE100_RUNTIME.sha256\n' "$fingerprint" | sha256sum --check --strict --status -; then
    printf '%s\n' 'アプリの識別値と実行ファイル照合表が一致しません。' >&2
    exit 1
fi
version="$(<VERSION)"
if [[ ! "$version" =~ ^1\.0\.98-se100\.[0-9]+$ || "$#" -gt 1 ]]; then
    printf '%s\n' '使い方: bash install-se100-application.sh [新しい配置先]' >&2
    exit 1
fi
requested="${1:-$HOME/jt-se100-workspace-$version}"
if [[ $# -eq 1 && "$1" != /* ]]; then
    printf '%s\n' '配置先を指定する場合は絶対パスを使ってください。' >&2
    exit 1
fi
parent="$(dirname -- "$requested")"
mkdir -p -- "$parent"
parent="$(realpath -e -- "$parent")"
destination="$parent/$(basename -- "$requested")"
if [[ -e "$destination" || -L "$destination" ]]; then
    printf '既に存在するため配置を中止しました。 %s\n' "$destination" >&2
    exit 1
fi

staging="$(mktemp -d "$parent/.jt-se100-app.XXXXXX")"
trap 'rm -rf -- "$staging"' EXIT
cp --parents -- "${files[@]}" "$staging"
cp -- PACKAGE.sha256 "$staging"
# Only copy the exact model and library files named in this edition's runtime manifest.
sha256sum --check --strict --status SE100_RUNTIME.sha256
while read -r checksum name; do
    case "$name" in
      voice/python/*|voice/ggml-base.bin)
        [[ "$name" != *".."* && "$(realpath -e -- "$name")" == "$package/$name" ]]
        cp --parents -- "$name" "$staging"
        ;;
    esac
done < SE100_RUNTIME.sha256
(
    cd "$staging"
    sha256sum --check --strict --status PACKAGE.sha256
    sha256sum --check --strict --status SE100_RUNTIME.sha256
    test -r acceptance-54/stage-51.py
    test -r acceptance-54/verify-original-cases-51.py
    test -r verify-se100.sh
    test -r verify-se100-54.sh
)
mv -nT -- "$staging" "$destination"
if [[ -e "$staging" ]]; then
    printf '配置中に同名のディレクトリが作られたため中止しました。 %s\n' "$destination" >&2
    exit 1
fi
printf 'SE100版 JT %s のアプリを配置しました。 %s\n' "$version" "$destination"
