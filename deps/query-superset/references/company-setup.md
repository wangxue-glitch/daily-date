# Company connection defaults

Use these non-secret defaults when running `configure` for an employee:

- Superset URL: `https://superset.akulaku.com`
- Database ID: `755` (shared default; if doctor returns database permission errors, switch to the employee’s personal SQL Lab connection such as `presto_<username>` and its numeric ID)
- Default schema: `hive`
- SQL editor ID: `kEA7Jhq3u`
- Query timeout seconds: `300`
- Session reuse hours: `12`

Ask the employee for their own username. Run `auth` in an interactive terminal so the password is hidden while typed.

Do not ask the employee to paste a password, Cookie, CSRF token, or session into chat. Do not copy credentials from the computer that built this package.
