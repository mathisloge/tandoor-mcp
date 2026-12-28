# tandoor-mcp

A [claude.ai](https://claude.ai) connector (remote MCP server) that plans recipes with you and saves them into
[Tandoor Recipes](https://tandoor.dev).

- **Plan, then save.** `plan_recipe` checks a draft against Tandoor without writing anything: which foods and units
  match, which are uncertain, what would be created. Only `save_recipe` writes.
- **Base recipes.** A combination uses base recipes with a factor (lasagne = bolognese ×1 + béchamel ×2). They are
  copied in at that factor, so amounts on the shopping list are right.
- **Careful edits.** Changing a recipe touches only what the plan showed. Attached files, hidden ingredient tables and
  whatever else you set up in Tandoor stay.
- **Undo.** Every change to an existing recipe first saves its old state. `recipe_history` lists these states and
  `restore_recipe` brings one back, attached files and display settings included. Nothing is ever deleted.

I built this for my own kitchen, and it stays that way: the tool descriptions and messages are in **German**, base
recipes are the ones with the keyword `Grundrezept`, and login is GitHub only, for a single account. If that suits
you too, feel free to use it.

## Setup

You need a Tandoor instance and a public HTTPS address for the connector.

1. Create a [GitHub OAuth app](https://github.com/settings/developers) with the callback URL
   `https://<your-connector>/auth/callback`.
2. Copy [.env.example](.env.example) to `.env` and fill it in.
3. Run the image behind your reverse proxy (port 8000):

   ```yaml
   services:
     tandoor_mcp:
       image: ghcr.io/mathisloge/tandoor-mcp:latest # or an exact version
       restart: unless-stopped
       env_file: .env
       volumes:
         - tandoor_mcp_data:/data # login state and recipe snapshots
   volumes:
     tandoor_mcp_data:
   ```

4. In claude.ai, add a custom connector with the URL `https://<your-connector>/mcp` and log in with GitHub.
5. Optional: put [these instructions](docs/claude-project-instructions.md) into a claude.ai project.

Anyone with a GitHub account can finish the login, but only `ALLOWED_GITHUB_USER_ID` can see or call the tools.

## Development

Only Docker is needed.

```bash
./run-tests.sh         # unit tests
./run-integration.sh   # live tests against a throwaway Tandoor
```

Commits follow [Conventional Commits](https://www.conventionalcommits.org). Every push to `main` that contains a
`feat`, `fix` or breaking change is released by [commitizen](https://commitizen-tools.github.io/commitizen/): version,
changelog, tag, GitHub release and image.

## License

[MIT](LICENSE)
