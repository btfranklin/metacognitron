# Release Metacognitron

The release workflows use the GitHub repository `btfranklin/metacognitron` and
the PyPI project `metacognitron`.

## Set up publication

1. Create the GitHub repository with `main` as its default branch.
2. Create the GitHub Actions environment named `release`.
3. Add a [pending publisher on PyPI](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
   for project `metacognitron`. Set the owner to `btfranklin`, repository to
   `metacognitron`, workflow to `python-publish.yml`, and environment to `release`.
4. Set the repository secret `OPENAI_API_KEY` to enable draft notes from Release
   Notes Scribe. You can also write a draft release in GitHub. PyPI publication
   uses Trusted Publishing.

## Release a version

1. Set the package version in `pyproject.toml` and run the Python and browser
   checks from the [README](../README.md).
2. Push a tag that matches the package version. For example, use `v0.1.0` for
   version `0.1.0`. The draft release workflow runs the checks for this tag.
3. Review the draft release and publish it on GitHub. The publish workflow
   checks the tag against the package version, builds both distributions, and
   uploads those files to PyPI.
4. Install the published package in a clean Python environment and check that
   `import metacognitron` works.
