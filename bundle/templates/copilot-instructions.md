## API and service tests

- Do NOT use a terminal, PowerShell, curl or `Invoke-WebRequest` for requests to APIs or services; use the
  `service-test-simple` MCP tools: `send_request`, `assert_response`, `check_connection`.
- Give the checks as `assertions` lines (`status = 200`, `count Items >= 1`, `Field = value`, `for each LIST: A <= B`
  ...): the MCP server evaluates them. Report every assertion (check, expected, actual, passed), not only the result.
- Nothing is hidden: passwords, tokens and headers go into the request as given and are shown as sent.
- When a request fails, show `problem`, the error `phase`, `chain`, `likely_causes` and `trace_file`; for timeouts and
  connection errors run `check_connection`.
