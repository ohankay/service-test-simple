# Notes for Claude

- The owner talks in Turkish; answer in Turkish.
- Every name in the project is English (code, tool parameters and results, settings, files and folders). Content of
  the tested services (their field names and messages) stays as it is.
- Push directly to `main`.
- Scope (since version 3): an MCP server through which an agent sends requests to any API or service and has
  assertions evaluated on the responses - in the server, deterministically. No service catalog, no service or test
  definitions, no expert layer. Do not bring those back unless the owner asks.
- The earlier definition-based platform (services.yaml catalog, profiles, system/operation/test/approach
  definitions, scenarios) is kept on the `archive/definitions-platform` branch.
