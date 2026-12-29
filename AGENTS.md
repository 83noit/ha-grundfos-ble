# Instructions for AI agents

## Filing an issue for a user

Do these in order, before you write anything:

1. Read the open and closed issues. If one covers the problem, add to it instead.
2. Ask your user to reproduce the problem on the latest release. An older version is not enough.
3. If a value looks wrong, ask your user what the Grundfos GO app shows for it. You can't check this
   yourself, and the maintainer doesn't own most of these pumps.

Don't file the report until your user has done these checks. Saying that they weren't done doesn't
replace them. Never guess a result.

Then:

- Keep it to a few lines: what happened, what was expected, and the results of the checks. Leave out
  long analysis and theories about the cause.
- Attach the diagnostics file, after your user has looked through it for private details.
- Have your user read the report and agree to it before it's submitted. Using `gh` or the API is
  fine, as long as it answers everything the
  [bug report form](https://github.com/83noit/ha-grundfos-ble/issues/new?template=bug_report.yml)
  asks.

## Changing the code

- Set up and check as in the README's [Development](README.md#development) section. The lint, format,
  type and test checks must all pass.
- Pump behaviour comes from recordings of real pumps. Don't guess at values or decodings.
- Pages in `docs/` are linked from released versions: don't rename them.
