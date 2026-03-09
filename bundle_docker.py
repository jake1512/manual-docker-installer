import os
import re
import sys
import tarfile
import urllib.request
import shutil

BASE_URL = "https://download.docker.com/linux/"

DOCKER_PACKAGES = [
    "containerd.io", "docker-ce", "docker-ce-cli",
    "docker-buildx-plugin", "docker-compose-plugin",
]

# OSes that use .deb packages; all others are assumed to use .rpm
DEBIAN_BASED = {"ubuntu", "debian", "kali", "raspbian"}

# Architectures shown to the user; filters out irrelevant dirs on the server
COMMON_ARCHS = {"amd64", "arm64", "x86_64", "s390x", "ppc64le"}


def fetch_html(url):
    """Fetches HTML content from a URL."""
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
        )
        with urllib.request.urlopen(req, timeout=20) as response:
            return response.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"  Error fetching {url}: {e}")
        return ""


def fetch_subdirs(url):
    """Returns a sorted list of subdirectory names linked from a Docker download page."""
    html = fetch_html(url)
    links = re.findall(r'href="([^"./][^"]*/)"', html)
    return sorted({link.rstrip("/") for link in links})


def get_selection(options, prompt):
    """Displays a numbered multi-column menu and returns the user's chosen option."""
    if not options:
        print("No options found. Exiting.")
        sys.exit(1)

    print(f"\n{prompt}")

    items_per_column = 10
    num_columns = (len(options) + items_per_column - 1) // items_per_column
    col_width = max(len(str(opt)) for opt in options) + 8  # room for index + padding

    for row in range(min(len(options), items_per_column)):
        line = ""
        for col in range(num_columns):
            idx = col * items_per_column + row
            if idx < len(options):
                line += f"{idx + 1}. {options[idx]}".ljust(col_width)
        print(line)

    while True:
        try:
            choice = input(f"Select an option (1-{len(options)}): ").strip()
            if choice and 1 <= int(choice) <= len(options):
                return options[int(choice) - 1]
        except ValueError:
            pass
        print("Invalid selection.")


def find_latest_packages(package_names, filenames):
    """
    For each package name, finds the latest version filename from a list.
    Matches on name followed by a version separator and digit to exclude
    variants like 'docker-ce-rootless-extras'.
    Returns a dict mapping package name -> filename.
    """
    latest = {}
    for pkg in package_names:
        pattern = re.compile(rf"^{pkg}[-_]\d.*")
        matches = sorted(f for f in filenames if pattern.match(f))
        if matches:
            latest[pkg] = matches[-1]
    return latest


def download_file(url, dest):
    """Downloads a file from url to dest path, showing a progress bar."""
    filename = os.path.basename(dest)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as response:
            total_size = int(response.headers.get("content-length", 0))
            downloaded = 0

            with open(dest, "wb") as f:
                while chunk := response.read(16 * 1024):
                    f.write(chunk)
                    downloaded += len(chunk)
                    if total_size:
                        pct = downloaded / total_size
                        bar = "█" * int(40 * pct) + "-" * (40 - int(40 * pct))
                        sys.stdout.write(f"\r  Downloading {filename[:30]}... [{bar}] {pct:.1%}")
                        sys.stdout.flush()

        sys.stdout.write("\n")
        return True
    except Exception as e:
        print(f"\n  Failed to download {url}: {e}")
        return False


def generate_install_script(os_slug):
    """Generates a bash install script appropriate for the given OS."""
    install_cmd = "sudo dpkg -i *.deb" if os_slug in DEBIAN_BASED else "sudo rpm -ivh *.rpm"

    script = f"""#!/bin/bash
# Docker Offline Installer
echo "Starting offline installation..."
cd "$(dirname "$0")"

{install_cmd}

if [ $? -eq 0 ]; then
    echo "Installation successful. Starting Docker service..."
    sudo systemctl enable --now docker || sudo service docker start
else
    echo "Installation had errors. Some dependencies might still be missing."
fi

echo "Cleaning up..."
DIR="$(cd "$(dirname "${{BASH_SOURCE[0]}}")" && pwd)"
(sleep 2 && rm -rf "$DIR") &
PARENT_DIR="$(dirname "$DIR")"
find "$PARENT_DIR" -maxdepth 1 -name "docker_bundle_*.tar.gz" -delete
echo "Cleanup scheduled. Process complete."
"""
    return script.replace("\r\n", "\n")


def create_tarball(tarball_path, source_dir):
    """Creates a .tar.gz from source_dir, marking install.sh as executable.

    Files are stored under a top-level directory matching the source_dir name,
    so extracting the tarball produces a self-contained folder.
    """
    top_dir = os.path.basename(source_dir)
    with tarfile.open(tarball_path, "w:gz") as tar:
        for root, _, files in os.walk(source_dir):
            for filename in files:
                full_path = os.path.join(root, filename)
                arcname = os.path.join(top_dir, os.path.relpath(full_path, source_dir))
                info = tar.gettarinfo(full_path, arcname=arcname)
                if filename == "install.sh":
                    info.mode = 0o755
                with open(full_path, "rb") as f:
                    tar.addfile(info, f)


def main():
    print("=== Docker Offline Installer Bundler ===")

    # --- OS Selection ---
    os_options = [o for o in fetch_subdirs(BASE_URL) if o not in ("static", "icons")]
    os_slug = get_selection(os_options, "Select OS:")

    # --- Version / Codename Selection ---
    # Debian-based distros list codenames under /dists/ (e.g. "jammy").
    # RPM-based distros list version numbers directly under the OS directory.
    versions = fetch_subdirs(f"{BASE_URL}{os_slug}/dists/")
    use_deb = bool(versions)

    if use_deb:
        version_slug = get_selection(versions, f"Select {os_slug} Codename:")
        arch_list_url = f"{BASE_URL}{os_slug}/dists/{version_slug}/pool/stable/"
        file_ext = "deb"
    else:
        versions = fetch_subdirs(f"{BASE_URL}{os_slug}/")
        versions = [v for v in versions if v[0].isdigit() or v == "stable"]
        version_slug = get_selection(versions, f"Select {os_slug} Version:")
        arch_list_url = f"{BASE_URL}{os_slug}/{version_slug}/"
        file_ext = "rpm"

    # --- Architecture Selection ---
    arch_options = [a for a in fetch_subdirs(arch_list_url) if a in COMMON_ARCHS]
    arch = get_selection(arch_options, "Select Architecture:")

    # --- Fetch Available Package Filenames ---
    if use_deb:
        pkg_url = f"{BASE_URL}{os_slug}/dists/{version_slug}/pool/stable/{arch}/"
    else:
        pkg_url = f"{BASE_URL}{os_slug}/{version_slug}/{arch}/stable/Packages/"

    print(f"\nFetching Docker packages from {pkg_url}...")
    html = fetch_html(pkg_url)
    all_filenames = re.findall(rf'href="([^"]+\.{file_ext})"', html)
    packages = find_latest_packages(DOCKER_PACKAGES, all_filenames)

    if not packages:
        print(f"No matching Docker packages found for {os_slug} {version_slug} {arch}.")
        sys.exit(1)

    # --- Download Packages ---
    bundle_name = f"docker_bundle_{os_slug}_{version_slug}_{arch}"
    bundle_dir = os.path.join(os.getcwd(), bundle_name)

    if os.path.exists(bundle_dir):
        shutil.rmtree(bundle_dir)
    os.makedirs(bundle_dir)

    print(f"\nDownloading {len(packages)} packages...")
    for filename in packages.values():
        download_file(pkg_url + filename, os.path.join(bundle_dir, filename))

    # --- Write Install Script ---
    with open(os.path.join(bundle_dir, "install.sh"), "wb") as f:
        f.write(generate_install_script(os_slug).encode("utf-8"))

    # --- Create Tarball ---
    tarball_name = f"{bundle_name}.tar.gz"
    print(f"\nCreating {tarball_name}...")
    create_tarball(tarball_name, bundle_dir)

    shutil.rmtree(bundle_dir)
    print(f"\nSuccess! Offline bundle created: {tarball_name}")
    print(f"To install: tar -xzvf {tarball_name} && cd {bundle_name} && sudo ./install.sh")


if __name__ == "__main__":
    main()
