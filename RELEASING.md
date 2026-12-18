# Releasing

Releases are manual and tagged. Deployments pin an exact wheel by sha256; nothing updates on its own.

1. `main` is green: `python -m pytest tests -q` in a clean venv with the package installed from a wheel.
2. Pre-publish scan (every push is public): no deployment-specific names, hosts, emails or secrets
   (`trufflehog filesystem .` reports nothing verified; placeholders never look like credentials).
3. Update `CHANGELOG.md` and the version in `pyproject.toml`.
4. Tag: `git tag -a vX.Y.Z -m "vX.Y.Z"` and push the tag.
5. Build the wheel from a clean checkout of the tag, reproducibly:

   ```
   git clone --branch vX.Y.Z --depth 1 https://github.com/Expowerer/veilback.git && cd veilback
   SOURCE_DATE_EPOCH=$(git log -1 --format=%ct) python -m build --wheel
   sha256sum dist/*.whl
   ```

6. Publish the sha256 with the release notes. A deployment vendors the wheel and records tag, commit,
   sha256 and the build command next to it; its CI rebuilds from the tag and must match the sha256.

Security fixes follow the same steps as a patch release (`vX.Y.Z+1`) and are announced in the advisory.
