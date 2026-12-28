#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
root=$stage/root
mkdir -p "$root/app" "$root/tmp"
chmod 1777 "$root/tmp"
bundle() {
    local src=$1 dest=$2 lib
    install -Dm755 "$src" "$root$dest"
    while read -r lib; do
        install -Dm755 "$lib" "$root$lib"
    done < <(ldd "$src" | awk '/=> \// {print $3} /^\s*\// {print $1}' | sort -u)
    local loader
    loader=$(readelf -l "$src" | sed -n 's/.*interpreter: \(.*\)]/\1/p')
    if [[ -n "$loader" ]]; then install -Dm755 "$loader" "$root$loader"; fi
}
mkdir -p build
blood build emulator.main -o build/azure-emulator
bundle build/azure-emulator /app/azure-emulator
install -Dm644 LICENSE "$root/app/LICENSE"
ssl=$(ldd "$(command -v openssl)" | awk '/libssl.so/ {print $3}')
bundle "$ssl" "/usr/lib/$(basename "$ssl")"
bash packaging/cert.sh "$root/app/keyvault/.runtime"
docker build -t "${IMAGE:-azure-emulator:local}" -f packaging/Dockerfile "$stage"
