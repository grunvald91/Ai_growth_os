#!/usr/bin/env bash
# Install and verify Growth CI's media dependencies, without relaxing APT trust.
set -euo pipefail

required=(ffmpeg fonts-dejavu-core poppler-utils tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng)
missing=()
for package in "${required[@]}"; do
  if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -qx 'install ok installed'; then
    missing+=("$package")
  fi
done

if [ "${#missing[@]}" -gt 0 ]; then
  . /etc/os-release
  test "$ID" = ubuntu && test "$VERSION_CODENAME" = jammy
  test "$(dpkg --print-architecture)" = amd64

  # Each attempt uses fresh index storage, the Ubuntu archive keyring and all
  # three pockets. Never install from partially updated or stale indexes.
  work=$(mktemp -d)
  chmod 755 "$work"
  trap 'sudo rm -rf -- "$work"' EXIT

  try_mirror() {
    local archive=$1 security=$2 attempt=$3
    local sources="$work/sources-$attempt.list" lists="$work/lists-$attempt"
    mkdir -m 755 "$lists" || return 1
    printf '%s\n' \
      "deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] $archive jammy main universe" \
      "deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] $archive jammy-updates main universe" \
      "deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] $security jammy-security main universe" > "$sources" || return 1
    chmod 644 "$sources" || return 1
    local -a apt_options=(
      -o "Dir::Etc::sourcelist=$sources"
      -o Dir::Etc::sourceparts=-
      -o "Dir::State::lists=$lists"
      -o Acquire::Languages=none
      -o Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false
      -o Acquire::IndexTargets::deb::CNF::DefaultEnabled=false
      -o Acquire::Retries=1
      -o Acquire::http::Timeout=25
      -o Acquire::https::Timeout=25
      -o APT::Update::Error-Mode=any
      -o Acquire::AllowInsecureRepositories=false
      -o Acquire::AllowDowngradeToInsecureRepositories=false
      -o APT::Get::AllowUnauthenticated=false
      -o Acquire::Check-Valid-Until=true
    )
    echo "MEDIA_APT_ATTEMPT=$attempt archive=$archive security=$security"
    sudo timeout --kill-after=10s 180 apt-get "${apt_options[@]}" update || return 1
    # Complete downloads before running dpkg; network failure may safely
    # switch mirrors without leaving a partially unpacked package.
    sudo timeout --kill-after=10s 240 apt-get "${apt_options[@]}" install -y --download-only --no-install-recommends "${missing[@]}" || return 1
    selected_options=("${apt_options[@]}")
    return 0
  }

  selected_options=()
  # Full community mirrors carry the security pocket as well; HTTPS and
  # signed, nonexpired archive metadata remain mandatory for each attempt.
  if try_mirror https://archive.ubuntu.com/ubuntu https://security.ubuntu.com/ubuntu 1 ||
     try_mirror https://mirror.cs.odu.edu/ubuntu https://mirror.cs.odu.edu/ubuntu 2 ||
     try_mirror https://mirrors.mit.edu/ubuntu https://mirrors.mit.edu/ubuntu 3; then
    echo "MEDIA_APT_DOWNLOAD_OK"
  else
    echo "::error::All configured Ubuntu archive mirrors failed"
    exit 1
  fi
  # A dpkg failure is not a mirror failure: do not replay a failed install
  # or hide it. All archives must already be available and authenticated.
  sudo apt-get "${selected_options[@]}" install -y --no-download --no-install-recommends "${missing[@]}"
fi

for package in "${required[@]}"; do
  dpkg-query -W -f='${Status}' "$package" | grep -qx 'install ok installed'
done
ffmpeg -version
ffprobe -version
pdftoppm -v
tesseract --version
languages=$(tesseract --list-langs)
grep -qx rus <<< "$languages"
grep -qx eng <<< "$languages"
echo "MEDIA_TOOLS_VERIFIED"
