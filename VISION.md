# Canon's vision

Adding the fiftieth feature to a FastAPI app should feel as straightforward
as adding the first. You should be able to read a feature and see who can
call it, what can fail and what a client will receive.

Canon is opinionated. When teams keep solving the same problem, we want to
give them one good way to solve it. Declaring an error once in Python should
be enough for the server, the API contract and the generated clients to agree
on what it means, whether it arrives over HTTP, SSE or a WebSocket.

## What belongs where

- **FastAPI** provides routing, dependency resolution and request handling.
  Use its conventions wherever they already express what the developer needs.
- **Canon** brings features together and enforces the rules they declare.
  A gate on a router applies to every route added later. Moving work from
  an endpoint to a background worker should let you reuse the same services
  and catch missing dependencies before the worker starts.
- **The application** owns business decisions. It decides who can invite a
  project member, how to verify an identity and what to store.

The same boundary applies to integrations. Canon can manage a database
transaction for the lifetime of a request. Queries and business rules stay
with the application. An app that never uses a database should never have
to configure one.

## How we choose abstractions

Start with a real use case. Then try to break the design with a different one.

A chat streams tokens. An export reports progress. If the browser disconnects,
the chat may stop generating while the export keeps running. Both clients
need to distinguish completion, a reported failure and a lost connection.
That distinction belongs in Canon's stream protocol. Whether to cancel the
work belongs to the application.

## Before adding a public API

1. What does a developer have to repeat or remember today? What happens
   if they forget?
2. Which guarantee still matters when the payload, workflow or lifetime changes?
3. Can an existing declaration provide it? Can we catch a mistake earlier
   or remove something the developer has to keep in sync?

If the second use case needs a growing list of switches, reconsider the
boundary. If the only thing the cases share is similar-looking code, keep
the solution in the app until the common behavior is clear.
