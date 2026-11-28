# AUR package

`PKGBUILD` and `.SRCINFO` are the [orbitop](https://aur.archlinux.org/packages/orbitop) package on the
Arch User Repository. The AUR keeps them in a git repository of its own; this folder is the copy kept with
the code. Change them here first, then copy them over.

## First publish (once)

1. Make an account at <https://aur.archlinux.org/register>.
2. Give it an SSH key. A key used only for the AUR is the easiest to revoke later:

   ```bash
   ssh-keygen -t ed25519 -f ~/.ssh/aur
   ```

   Paste the contents of `~/.ssh/aur.pub` into **My Account → SSH Public Key**, then point SSH at it in
   `~/.ssh/config`:

   ```
   Host aur.archlinux.org
     IdentityFile ~/.ssh/aur
     User aur
   ```

3. From the repository root, clone the package (git warns that it is empty; that is expected) and push.
   The first push creates the package:

   ```bash
   git clone ssh://aur@aur.archlinux.org/orbitop.git ~/aur/orbitop
   cp packaging/aur/PKGBUILD packaging/aur/.SRCINFO ~/aur/orbitop/
   cd ~/aur/orbitop
   git add PKGBUILD .SRCINFO
   git commit -m "Initial release: 1.0.0"
   git push
   ```

AUR commits are public, author name and email included. The clone uses your global git identity unless
you set `git config user.email` inside it.

## Each release

Once the `vX.Y.Z` tag is on GitHub, in this folder:

```bash
sed -i 's/^pkgver=.*/pkgver=X.Y.Z/; s/^pkgrel=.*/pkgrel=1/' PKGBUILD
updpkgsums                         # downloads the tag's tarball and records its checksum
makepkg -f                         # builds the package and runs the tests
makepkg --printsrcinfo > .SRCINFO
```

Then copy `PKGBUILD` and `.SRCINFO` into `~/aur/orbitop`, commit ("Update to X.Y.Z") and push. For a fix
to the packaging alone, raise `pkgrel` instead; no new tag is needed.

For a second opinion, `namcap PKGBUILD *.pkg.tar.zst` (from the `namcap` package) checks both.
