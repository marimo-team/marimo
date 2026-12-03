# Host protocol definitions

The host owns notebook state. Clients read immutable records from a snapshot,
follow updates on the event stream, and request changes through HTTP operations.
Each record has an owner and a lifetime. A notebook survives a runtime restart.
An output belongs to the execution that produced it. Reconnecting a client
preserves both. See the [notebook model](../../protocols/host/spec.md#the-notebook-model).

## Where does a feature belong?

| Use | When |
| --- | --- |
| [Host protocol](src/Host.ts) | Independent hosts and clients need to rely on the same behavior. Use an RFC to agree on changes to that shared contract. |
| [Experimental protocol](../../protocols/host/experimental/README.md) | The feature is a candidate for the host protocol. Try it in a host and client to learn what should be standardized. An RFC can start during that work. |
| [Marimo extension](src/marimo.ts) | The marimo editor needs the feature and there is no current plan to standardize it. Extensions use the same HTTP transport and notebook stream. They are outside the protocol and can change between marimo releases. |

Use [`defineHostExtension`](src/marimo/defineHostExtension.ts) to declare
a notebook-scoped record, its session modes, and any operations on the marimo host.
For example, `modes: ["edit"]` opens the extension in `marimo edit`. Use
`["edit", "run"]` to open it in served apps as well. A client's permissions
still govern which operations it can call.
The [binding generators](../../protocols/host/README.md#change-a-contract)
use that definition for Python and TypeScript.

## Implement a host

```ts
import { HttpApiBuilder } from "effect/http-api";
import { Host } from "@marimo-team/host-protocol";

const NotebookRoutes = HttpApiBuilder.group(Host.Api, "Notebook", (handlers) =>
  handlers.handleAll(notebookHandlers),
);
```

Provide `Host.RequestValidation.layer` to the route groups to return an
`invalid-request` problem when a request fails decoding. Also provide a layer
for `Host.HostToken` that checks the host record's token.

## Connect with Effect

```ts
import { Effect } from "effect";
import { HttpApiClient } from "effect/http-api";
import { Host } from "@marimo-team/host-protocol";

const cancel = Effect.gen(function* () {
  const client = yield* HttpApiClient.make(Host.Api, { baseUrl });
  return yield* client.Notebook.cancel({
    params: { notebookId, runId },
    headers: { idempotencyKey },
  });
});
```

For a client without Effect, use [`@marimo-team/client`](../client/README.md).

## Working on the package

```sh
pnpm --dir packages/host-protocol typecheck
pnpm --dir packages/host-protocol test
pnpm --dir packages/host-protocol lint
pnpm --dir packages/host-protocol build
```

After a change to the definitions,
[regenerate and check all outputs](../../protocols/host/README.md#change-a-contract).
