---
name: query-superset
description: Run safe read-only SQL against a Superset SQL Lab database on Windows, including first-time configuration, Windows DPAPI credential storage, session reuse, metadata discovery, result export, run evidence, and readable error diagnosis. Use when a user asks to query Superset/Hive/Presto, inspect tables or columns through information_schema, test database connectivity, export a bounded query result, or explain why a Superset query failed.
---

# Query Superset

Use the bundled Python script as the only query implementation. Keep SQL generation, authentication, execution, result saving, and error reporting in this one path.

## 1. Check whether the machine is ready

Run:

```powershell
python scripts/superset_query.py status
python scripts/superset_query.py doctor
```

If configuration or credentials are missing, tell the user exactly which setup step is needed. Never ask the user to paste a password into chat or place it in a repository.

For first-time setup, run these commands in an interactive Windows terminal:

```powershell
python scripts/superset_query.py configure
python scripts/superset_query.py auth
```

If [references/company-setup.md](references/company-setup.md) exists, use its non-secret company defaults during `configure`. Ask the user for their own username. Run `auth` in an interactive terminal so the password stays hidden while typed.

`auth` hides the password while typing and stores it with Windows DPAPI. DPAPI means Windows encrypts the password so that the same Windows user can decrypt it; the plaintext password is not written to disk.

After first-time setup:

```powershell
python scripts/test_superset_query.py
python scripts/superset_query.py status
python scripts/superset_query.py doctor
```

`doctor` must execute a real `SELECT 1`. If a check fails, inspect the structured error and fix the installation path, Python dependency, configuration, authentication, certificate, or company-network problem before reporting success. Do not disable TLS verification or relax the read-only policy to make a test pass.

## 2. Form a query that the connection can execute

Read [references/capabilities.md](references/capabilities.md) before writing unfamiliar SQL or diagnosing a failure.

Follow these rules:

1. Send exactly one read-only statement.
2. Use `SELECT`, `WITH ... SELECT`, or `EXPLAIN SELECT`.
3. Use `information_schema.tables` and `information_schema.columns` instead of `SHOW` or `DESCRIBE`.
4. Aggregate first when the user needs a conclusion rather than raw detail.
5. Add a date, product, entity, or other business boundary whenever possible.
6. Add `LIMIT` to exploratory detail queries. Do not add `LIMIT` to a final aggregation merely out of habit.
7. Do not try `CREATE`, CTAS, `INSERT`, `UPDATE`, `DELETE`, `DROP`, or multi-statement SQL through this connection.

## 3. Execute and inspect the result

Prefer a SQL file when the query is more than a few lines:

```powershell
python scripts/superset_query.py run --sql-file C:\path\query.sql
```

For a small query:

```powershell
python scripts/superset_query.py run --sql "SELECT 1 AS connection_test"
```

The command prints a small JSON summary and preview. It saves the complete result, SQL, and a manifest under the current user's local application-data directory unless `--no-save` is explicitly used. The manifest records what ran, when it ran, duration, row count, hashes, and the Superset `query_id`; it never records the password or cookies.

When the user asks for a specific output path, use:

```powershell
python scripts/superset_query.py run --sql-file C:\path\query.sql --output C:\path\result.csv
```

Do not paste large or sensitive result sets into chat. Summarize the answer and provide the local result path.

## 4. Handle failures without blind retries

The script separates authentication, query policy, SQL syntax, missing object, permission, resource, timeout, network, and server errors. Use the returned `category`, `message`, `query_id`, and `details` to explain the actual failure.

Do not repeatedly retry these categories:

- `policy`: the statement type is blocked.
- `sql`: the SQL is invalid.
- `object`: a table or column was not found.
- `permission`: the account lacks access.
- `resource`: the query exceeds available memory or cluster resources.

For `auth`, rerun `auth` only if the password changed or the stored credential is invalid. For `network`, first confirm the company network or access client is connected. Automatic retries are intentionally short and limited to transient network or server failures.

## 5. Preserve the safety boundary

- Use only an Agent and model approved by the user's organization for the data involved.
- Keep configuration, encrypted credentials, encrypted sessions, results, and run logs outside Git.
- Keep TLS certificate verification enabled. A company CA bundle can be configured when an internal certificate requires it.
- Never ask the user to locate or paste cookies or CSRF tokens. The bundled client obtains and encrypts them automatically.
- Never print or copy cookies, CSRF tokens, passwords, or decrypted DPAPI content.
- Treat every result as company data unless the user confirms otherwise.
- Prefer aggregates and minimal columns because SQL, previews, and explanations may enter the Agent context.
- Do not introduce DuckDB, a second database, or a cache layer for ordinary queries. Save small results as CSV. Use a controlled database/VDI workflow when a genuinely large server-side intermediate table is required.
