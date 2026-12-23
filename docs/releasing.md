# Releasing

1. Set `__version__` in `src/docx_redline_axi/__init__.py`, commit, push, and wait for the tests to pass.
2. Tag that commit `vX.Y.Z` and push the tag. `.github/workflows/publish.yml` checks that the tag matches `__version__`, runs the tests and builds the package.
3. Approve the `pypi` deployment on the run's page in GitHub Actions. The package is then uploaded to PyPI, where a version cannot be replaced.
4. Check the release from outside the repository: `uvx docx-redline-axi@X.Y.Z --version`.

PyPI trusts this workflow by repository, file name (`publish.yml`) and environment (`pypi`), so renaming any of them needs the same change in the project's publishing settings on PyPI.

## AXI catalog entry

The catalog at https://axi.md is generated from `catalog.yaml` in [kunchenguid/axi](https://github.com/kunchenguid/axi). Add the entry to the end of `community`, run `pnpm run docs:gen`, and commit `catalog.yaml` with the regenerated files. Pull requests have to be raised through [no-mistakes](https://github.com/kunchenguid/no-mistakes) v1.30.1 or newer. A reviewer then reads the source at a pinned revision, so the tag has to exist first.

```yaml
  - name: docx-redline-axi
    url: https://github.com/akchan/docx-redline-axi
    author: akchan
    domain: Word documents
    description: "Write edits into a .docx as Word tracked changes, marking only the changed words (or characters in Chinese, Japanese and Korean) - the source file is never modified, and the copy is written only after seven checks such as reversibility pass."
```
