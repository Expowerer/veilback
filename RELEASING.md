# Releasing

Releases are manual and tagged. Deployments pin an exact wheel by sha256; nothing updates on its own.

1. `main` is green: `python -m pytest tests -q` in a clean venv with the package installed from a wheel.
   Run it on Linux with Node, in parallel (`-n auto --dist loadfile`), against a **new, empty** PostgreSQL server, version 17 or newer (the unlock tests need it), that also has
   a second message language (`localedef -i de_DE -f UTF-8 de_DE.UTF-8` before the server starts). **A skipped test counts
   as a failure:** a deployment's CI may refuse it, and a guard that did not run proves nothing.
2. Pre-publish scan (every push is public): no deployment-specific names, hosts, emails or secrets
   (`trufflehog filesystem .` reports nothing verified; placeholders never look like credentials).
3. Update `CHANGELOG.md` and the version in `pyproject.toml`.
   Then write the hash list of the scripts for that version and commit it (a test fails until it is current):
   `python tools/verify_form.py --release . --write-manifest`.
4. **One commit per release.** Work happens on local branches; `main` gets exactly one commit for each version, and
   nothing else is pushed. On `main`:

   ```
   git merge --ff-only $(python tools/release_history.py make X.Y.Z <release branch>)
   git tag -a vX.Y.Z -m "vX.Y.Z"
   git push origin main vX.Y.Z
   ```

   The pre-push hook refuses anything else: turn it on once per clone with `git config core.hooksPath .githooks`.
   Tags up to v0.1.18 point at the earlier, longer history; their files are the same as those of the release commit.
5. Build the wheel from a clean checkout of the tag, reproducibly, **on Linux** (e.g. inside `python:3.14`),
   with setuptools pinned and no build isolation:

   ```
   git clone --branch vX.Y.Z --depth 1 https://github.com/Expowerer/veilback.git && cd veilback
   pip install "setuptools==84.2.1" build
   SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) python -m build --wheel --no-isolation
   sha256sum dist/*.whl
   ```

   A Windows build of the same tag gives a different sha256 (zip permission bits, and CRLF line endings from an
   autocrlf checkout end up in the wheel metadata); the code inside is identical, but the published hash is always
   the Linux build. v0.1.0 (Linux): `b6adfe961ce9f3dd1b10de0955c55682296f0d301cd4daed1857c41734e09b92`.

6. Publish the sha256 with the release notes. A deployment vendors the wheel and records tag, commit,
   sha256 and the build command next to it; its CI rebuilds from the tag and must match the sha256.

Going back to an earlier version is not supported: older code on an upgraded database shows again the reports
that HR or an administrator closed. To go back, restore the database backup made before the upgrade together with
the old code. Say in the changelog what an upgrade needs before the migrations.

Security fixes follow the same steps as a patch release (`vX.Y.Z+1`) and are announced in the advisory.
