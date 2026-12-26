# wiki-source-audit

Find uncited Markdown sources, articles with missing or broken citations, and overdue reviews in one local knowledge base. The CLI reads article headers and inventories source filenames. It writes a report to standard output and leaves the knowledge base unchanged.

## Try the example

Use Python 3.11 or later on Linux or macOS. The scanner requires POSIX directory descriptors and no-follow file access.

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python wiki_source_audit.py example --today 2030-04-10
    .venv/bin/python wiki_source_audit.py example --today 2030-04-11 --json

Expected output for the first run

    2030-04-10 | 2/2 sources cited | 1 articles | 0 entries skipped | 0 findings

The second run reports one overdue review in `wiki/chamber.md` and exits with code 1. Omit `--today` to use the local calendar date.

## Set up a knowledge base

Keep source documents under `raw/` and articles under `wiki/`. Both directories must exist. Nested folders and mixed-case Markdown extensions are supported. Put YAML front matter at the very start of each article:

    ---
    sources:
      - raw/thermal.md
      - raw/light.md
    review_due: 2030-04-10
    ---
    # Test chamber

- Each source is an exact, case-sensitive path from the knowledge base root, using forward slashes. A single string also works. Duplicate citations count once toward coverage.
- The optional fields `review_due` and `next_review` use YYYY-MM-DD. Each is checked separately. Reviews become overdue the day after the listed date.
- Only UTF-8 headers delimited by lines containing exactly three hyphens are parsed. The limit is 16 KiB including the delimiters. Explicit YAML tags, anchors, aliases, duplicate keys and nesting beyond 24 levels are rejected.
- Use repeated exclusions to skip specific files or subtrees. Paths are relative to the root and matched case-insensitively. Wildcards are unsupported.

    ```sh
    .venv/bin/python wiki_source_audit.py notes --exclude raw/archive --exclude wiki/drafts
    ```

## Read the report

| JSON code | What to check |
| --- | --- |
| invalid_source | The numbered citation is malformed, missing or outside the scan. Numbering starts at 1. |
| no_sources | The article has no matching citations, or has no header. |
| invalid_header | Check the YAML, encoding, size and closing delimiter. |
| unreadable | Check access to the article and rerun. |
| invalid_date | Use a valid calendar date in YYYY-MM-DD format. |
| overdue | Review the article and update the indicated date. |
| unreferenced | No valid citation was found in the scanned headers. |

Exit code 0 means no findings in scope. Code 1 means the report contains findings. Code 2 means the scan could not complete. Fatal diagnostics go to standard error. Fix header and read errors before judging uncited sources. Body links and skipped articles do not count.

## Scope and privacy

The tool never opens a path supplied by a citation. It matches the value against the source inventory. It does not open source files or parse article bodies. Reports include relative filenames and field positions, so review them before sharing. Invalid citation values, absolute paths and parser messages are omitted.

Supply a physical root path without parent traversal or symbolic links. The scanner skips hidden entries, symbolic links, multiply linked files, special files, non-printable names, and names containing a colon or backslash. It also skips these names before the first dot, ignoring case:

    private  restricted  secret  secrets  confidential  sensitive  私密  私人  隐私  受限  保密

Use explicit exclusions for any other sensitive names. A skipped directory counts as one entry. Ordinary non-Markdown files are ignored. Directory nesting beyond 64 levels stops the scan. Run against a stable local tree with trusted mounts.

## Tests

    .venv/bin/python -m unittest discover -s tests -v

The tests use the example and temporary directories. No network access is required after installing PyYAML.

## License

Project source is distributed under the [MIT License](LICENSE). PyYAML 6.0.3 (MIT) is installed separately and is not bundled.
