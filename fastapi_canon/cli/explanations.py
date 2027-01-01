import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from fastapi_canon.checks.rules import RULES


@dataclass(frozen=True, slots=True)
class _Explanation:
    meaning: str
    example: str
    repair: str
    guide: str


_DOCS = "https://github.com/mathisarends/fastapi-canon/blob/main/docs/"
_CHECKS = _DOCS + "23-checks-and-diagnostics.md#findings-and-coverage"
_UPGRADE_029 = _DOCS + "24-upgrading.md#older-versions"
_REQUIRE_GATES = _DOCS + "23-checks-and-diagnostics.md#require-access-gates"
_EXPLANATIONS = {
    "CAN001": _Explanation(
        (
            "A reachable application exception has a known Error mapping but is "
            "missing from the operation's raises declaration."
        ),
        (
            "The catalog includes missing = Error(error=Missing, status=404, "
            "code='missing'). The route raises Missing but omits raises=[missing]."
        ),
        (
            "Follow the trace to the raise site. Add the existing Error to raises= if "
            "callers should handle it. Handle or translate internal failures where "
            "the application can distinguish them from public errors."
        ),
        _DOCS + "07-error-checking.md",
    ),
    "CAN002": _Explanation(
        (
            "A supported explicit application exception path has no statically known "
            "Error mapping."
        ),
        (
            "@router.get('/items')\ndef read():\n    raise Missing()  # Missing has "
            "no public mapping."
        ),
        (
            "Declare missing = Error(error=Missing, status=404, code='missing') and "
            "add raises=[missing] to the gate, router or operation that owns the "
            "failure."
        ),
        _DOCS + "07-error-checking.md",
    ),
    "CAN003": _Explanation(
        (
            "A call or declaration could not be resolved, so errors on that path are "
            "unknown. This is incomplete source coverage, not a missing-mapping "
            "conclusion."
        ),
        (
            "An operation calls item.save() on a receiver of unknown type while "
            "application classes define save; the message lists the candidates."
        ),
        (
            "Annotate the receiver, or assign an expression to an annotated name "
            "first. Pass the missing import roots, or replace dynamic "
            "dispatch such as getattr(obj, name)(). Fix the top root causes in the "
            "report first."
        ),
        _DOCS + "07-error-checking.md#analysis-boundaries",
    ),
    "CAN004": _Explanation(
        (
            "An operation's own raises= lists an Error that no analyzed path raises. "
            "This is a note. It fails the check only with --fail-on note."
        ),
        (
            "@router.get('/items', raises=[missing, conflict])\ndef read():\n    "
            "raise Missing()  # Nothing raises Conflict."
        ),
        (
            "Remove the Error from the operation's raises= and regenerate clients. "
            "If installed code outside the roots raises it, add that package as a "
            "reference root. Errors of gates, Router, Feature and Dishka providers "
            "are never reported."
        ),
        _DOCS + "07-error-checking.md#findings-and-ci",
    ),
    "CANON-029-WEBSOCKET-WIRE-FIELDS": _Explanation(
        "WebSocket request fields need distinct flat validation names.",
        "A request field only accepts AliasPath('user', 'name').",
        (
            "Add a distinct flat AliasChoices alternative or enable validation by "
            "field name. Path parameters need a flat name matching the route "
            "placeholder. Regenerate WebSocket clients."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-PROBLEM-URI-DIAGNOSTICS": _Explanation(
        (
            "Strict SSE code generation now recognizes URI references in Canon "
            "problem schemas."
        ),
        (
            "An allowance for a uri-reference diagnostic on a generated problem's "
            "type or instance field is stale."
        ),
        (
            "Remove the stale allowance. If its file becomes empty, remove that file "
            "and its allow-diagnostics setting."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-FASTAPI-0165": _Explanation(
        "Canon 0.29 requires FastAPI >=0.165.",
        "The application pins FastAPI to 0.143.1.",
        (
            "Update the FastAPI pin and lockfile before upgrading Canon. Review your "
            "use of form defaults, JSON null bodies and extra fields in parameter "
            "models."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-NATIVE-SSE-ROUTES": _Explanation(
        "Declare typed HTTP event streams on router.sse.",
        "@router.sse('/events', methods=['POST'])",
        (
            "Use @router.sse.post('/events') for POST or @router.sse.get('/events') "
            "for GET. Pass route options directly to the decorator."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-WEBSOCKET-SIGNATURE-PARAMS": _Explanation(
        (
            "WebSocket methods and message streams take their request parameters from "
            "the handler signature."
        ),
        "async def rename(title: str) -> None: ...",
        (
            "Use named handler parameters or one positional-or-keyword Pydantic model "
            "for the entire params object. Regenerate WebSocket clients."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-WEBSOCKET-MODEL-REMOVED": _Explanation(
        "RpcModel was removed. Pydantic fields and aliases define the wire names.",
        "class Rename(RpcModel): ...",
        (
            "Inherit from BaseModel. Apply the alias and validation settings in the "
            "upgrade guide to retain camel-case wire names and rejection of extra "
            "fields."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-WEBSOCKET-CHANNEL-ROUTING": _Explanation(
        "APIRouter.channel() and RpcChannel.socket() were removed.",
        "router.channel('/ws', namespace='tasks')",
        (
            "Declare handlers with @tasks.ws.method() on tasks = "
            "Router(namespace='tasks'). Pass websocket=WebSocket('/ws') to the router "
            "for its own URL. Declare sockets with @router.socket(path) and use "
            "Annotated[T, Path()] in place of path_model=."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-WEBSOCKET-PATH-DECLARATIONS": _Explanation(
        (
            "Operations at the same WebSocket path need compatible declarations for "
            "each shared path variable."
        ),
        "Two WebSocket handlers use different aliases or constraints for project_id.",
        (
            "Align each handler's Path() type, alias and constraints with the shared "
            "URL placeholder."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-WEBSOCKET-CHANNEL-NAMESPACE": _Explanation(
        "Declare WebSocket operations on a router with a namespace.",
        "RpcChannel('tasks')",
        (
            "Use tasks = Router(namespace='tasks') and declare operations with "
            "@tasks.ws.method()."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-BODY-LIMIT-PROBLEMS": _Explanation(
        (
            "Canon's HTTP exception handling returns a 413 Problem Details response "
            "for fixed-length and streamed body-limit rejections."
        ),
        "A client parses the plain-text 413 response to an oversized Content-Length.",
        "Read the 413 response as application/problem+json.",
        _UPGRADE_029,
    ),
    "CANON-029-WEBSOCKETS-FACADE": _Explanation(
        "Several imports moved out of the WebSocket facade.",
        "from fastapi_canon.websockets import Inject",
        (
            "Import Inject and WebSocket from fastapi_canon. Declare endpoints with "
            "@router.ws.method(), @router.ws.stream(), @router.socket(path) or "
            "@router.stream(path)."
        ),
        _UPGRADE_029,
    ),
    "CANON-029-COMPLETE-ERROR-CHECK": _Explanation(
        "The source checker follows more exception paths in Canon 0.29.",
        "A previously unresolved call now reports a missing raises= entry.",
        (
            "Run fastapi-canon check errors src --fail-on warning and review the new "
            "traces. Declare public failures, handle internal failures and use the "
            "reported root causes to resolve remaining CAN003 findings."
        ),
        _UPGRADE_029,
    ),
    "CANON-030-SKILL-NAME": _Explanation(
        "The bundled agent skill is now named fastapi-canon.",
        (
            "A project has the skill installed in .agents/skills/build-canon-backend "
            "or .claude/skills/build-canon-backend."
        ),
        (
            "Run uv run fastapi-canon skill install, then remove the old "
            "build-canon-backend skill directories."
        ),
        _DOCS + "24-upgrading.md#older-versions",
    ),
    "canon.composition.E001": _Explanation(
        (
            "The application cannot accept this composition at its current "
            "installation phase or with its current integration options."
        ),
        (
            "A different composition is installed on an app that already owns another "
            "installed composition."
        ),
        (
            "Install one compatible composition on a fresh app before startup and "
            "schema generation; inspect the finding's integration hint."
        ),
        _CHECKS,
    ),
    "canon.composition.E002": _Explanation(
        (
            "A module-level Router or Feature in a package listed under "
            "require-installed is missing from the checked application."
        ),
        (
            "refunds.py declares router = Router(prefix='/refunds'), but no Feature "
            "lists it. Its operations return 404."
        ),
        (
            "Add a Router to routers= of an installed Feature or to include= of an "
            "installed router. Add a Feature to Application. Delete declarations you "
            "no longer need."
        ),
        _DOCS + "23-checks-and-diagnostics.md#find-forgotten-routers-and-features",
    ),
    "canon.composition.E003": _Explanation(
        (
            "With require-gates, an installed operation has no gate and is not listed "
            "as public. Several ungated operations that share one listed name are "
            "reported too."
        ),
        (
            "@router.post('/refunds') on Router(prefix='/orders') without requires= "
            "lets anyone create a refund."
        ),
        (
            "Add requires= to the operation or its router. List an intentionally "
            "public operation ID under public-operations and an MCP name under "
            "public-mcp-operations."
        ),
        _REQUIRE_GATES,
    ),
    "canon.composition.E004": _Explanation(
        (
            "An entry of public-operations or public-mcp-operations names no "
            "installed operation, or one that is protected."
        ),
        "public-operations lists 'auth.login' after the route was renamed.",
        "Remove the entry or correct the name.",
        _REQUIRE_GATES,
    ),
    "canon.routing.E001": _Explanation(
        (
            "Router contributions are repeated or the application router factory is "
            "invalid."
        ),
        (
            "Feature(name='first', routers=[router]) and Feature(name='second', "
            "routers=[router]) reuse the same router instance."
        ),
        (
            "Contribute each router once and make router_factory return a fresh empty "
            "FastAPI APIRouter."
        ),
        _CHECKS,
    ),
    "canon.routing.E002": _Explanation(
        (
            "Visible HTTP operations have duplicate operation IDs, including "
            "collisions with existing app routes."
        ),
        "GET /first and GET /second both declare operation_id='items.read'.",
        (
            "Choose distinct explicit operation IDs or namespaces. Keep their "
            "generated consumer names stable and regenerate affected SDKs."
        ),
        _CHECKS,
    ),
    "canon.routing.E003": _Explanation(
        (
            "Two HTTP contributions have an ambiguous effective method/path after "
            "prefixes and equivalent parameter patterns are considered."
        ),
        (
            "GET /items/{item_id} and GET /items/{other_id:str} compete for the same "
            "route shape."
        ),
        (
            "Change a method/path or remove the duplicate contribution. Different "
            "operation IDs or hidden schemas do not change dispatch."
        ),
        _CHECKS,
    ),
    "canon.routing.E004": _Explanation(
        (
            "WebSocket contributions share an effective path, including native routes "
            "and the shared connection."
        ),
        (
            "Two features include WebSocket endpoints at /projects/{project_id}/ws "
            "after router prefixes are applied."
        ),
        (
            "Assign distinct effective WebSocket paths or remove duplicate "
            "registration. HTTP and WebSocket routes have separate ASGI scopes."
        ),
        _CHECKS,
    ),
    "canon.integrations.E001": _Explanation(
        (
            "A feature contributes a part or router MCP operations to an integration "
            "that the composition does not enable."
        ),
        (
            "Feature(name='tools', integrations=[McpMount(server=server, "
            "namespace='tools')]) requires Application(integrations=[Mcp()])."
        ),
        (
            "Enable the owning integration explicitly, for example "
            "Application(integrations=[Mcp(path='/mcp')]), or remove the part "
            "from the feature."
        ),
        _DOCS + "05-composition.md#integrations",
    ),
    "canon.integrations.E002": _Explanation(
        (
            "An enabled integration rejected the prepared composition, is missing "
            "its optional dependencies or installs into the FastAPI app of a Worker."
        ),
        "Telemetry() is enabled, but the otel extra is not installed.",
        (
            "Install the integration's extra and correct the options, routes or "
            "services named by the finding before startup."
        ),
        _DOCS + "05-composition.md#integrations",
    ),
    "canon.database.E001": _Explanation(
        "The declared tables cannot form a consistent database schema.",
        "Two features own orders, or orders.user_id references a missing users.id.",
        (
            "Include each table and its foreign key targets once, with one naming "
            "convention. For partial applications, list all table owners in "
            "Database(schema_features=...)."
        ),
        _DOCS + "09-database.md#configuration-and-ownership",
    ),
    "canon.mcp.E001": _Explanation(
        (
            "An application or feature HTTP route shadows the configured MCP endpoint "
            "or an OAuth discovery route."
        ),
        "An HTTP /mcp route overlaps the endpoint configured by Mcp(path='/mcp').",
        (
            "Move the conflicting HTTP route or choose a distinct MCP path, then "
            "rerun the composition check."
        ),
        _CHECKS,
    ),
    "canon.mcp.E002": _Explanation(
        "MCP authentication, discovery routes or middleware cannot be prepared.",
        (
            "A synchronous auth_factory raises while constructing the configured MCP "
            "authentication adapter."
        ),
        (
            "Use a synchronous factory that borrows the APP container without "
            "starting resources, and verify its returned adapter and optional MCP "
            "dependencies."
        ),
        _CHECKS,
    ),
    "canon.mcp.E003": _Explanation(
        "An MCP extension cannot be cloned or registered during the composition check.",
        "Mcp(extensions=...) contains two extensions with the same identifier.",
        (
            "Use extensions with distinct identifiers that can produce an unbound "
            "clone, then rerun the composition check."
        ),
        _CHECKS,
    ),
    "canon.mcp.E004": _Explanation(
        (
            "Two MCP tools, prompts or resources have the same name after their "
            "namespaces are applied."
        ),
        (
            "@router.mcp.tool(name='count') on Router(namespace='tasks.admin') and "
            "@router.mcp.tool(name='admin_count') on Router(namespace='tasks') both "
            "expose tasks_admin_count."
        ),
        "Set a distinct operation name, Router(namespace=) or McpMount(namespace=).",
        _DOCS + "12-mcp.md#a-tool",
    ),
    "canon.mcp.W001": _Explanation(
        (
            "The root router declares gates, but a feature mounts an MCP server that "
            "they do not protect and the MCP endpoint has no authentication."
        ),
        (
            "Application(router_factory=lambda: Router(requires=signed_in), "
            "integrations=[Mcp()]) serves the tools of "
            "Feature(integrations=[McpMount(...)]) "
            "without a login."
        ),
        (
            "Declare the tools with @router.mcp.tool() so the gates run, or pass "
            "Mcp(auth=...) or Mcp(auth_factory=...)."
        ),
        _DOCS + "12-mcp.md#authentication",
    ),
    "canon.database.W001": _Explanation(
        (
            "A message stream injects a service that holds the REQUEST-scoped "
            "database session, so one transaction and connection stay open until the "
            "message stream ends."
        ),
        (
            "@session.ws.stream()\nasync def run(conversations: "
            "Inject[Conversations]): ...  # Conversations takes an AsyncSession."
        ),
        (
            "Use services: Inject[Scoped[T]] and enter a fresh scope with "
            "`async with services.open() as service:` for each unit of work."
        ),
        _DOCS + "websockets/02-message-streams.md#database-work-in-a-stream",
    ),
    "canon.errors.E001": _Explanation(
        "Feature or policy error catalogs contain incompatible definitions.",
        (
            "Two features map Missing to the same public code with conflicting status "
            "values, 404 and 409."
        ),
        (
            "Share one compatible Error definition and type-base policy across "
            "contributions; preserve the intended public problem contract."
        ),
        _CHECKS,
    ),
    "canon.errors.W001": _Explanation(
        (
            "An Error maps a broad built-in exception, so an internal bug of that "
            "type is reported as a client error. A detail callable also publishes its "
            "message."
        ),
        (
            "Error(error=ValueError, status=422, code='invalid_input', detail=str) "
            "also catches a Pydantic ValidationError raised inside a service."
        ),
        (
            "Raise and map an exception class your application owns, such as class "
            "InvalidInput(Exception)."
        ),
        _DOCS + "02-errors.md#define-an-error",
    ),
    "canon.providers.E001": _Explanation(
        (
            "Provider sources, instrumentation declarations or the prepared Dishka "
            "dependency graph are invalid."
        ),
        (
            "A registered Service constructor needs a Port that no provider binds, or "
            "a provider factory returns a non-Provider value. An override may also "
            "replace a gate that no operation requires."
        ),
        (
            "Inspect the named feature/provider and missing-binding path; supply "
            "valid Provider sources and scope-compatible graph bindings. The check "
            "does not resolve runtime services."
        ),
        _CHECKS,
    ),
    "canon.providers.E002": _Explanation(
        (
            "A WebSocket method, stream, socket or gate injects a service without a "
            "binding in its scope, or its signature cannot be inspected."
        ),
        (
            "A WebSocket method accepts store: Inject[Store], but no feature provides "
            "Store."
        ),
        (
            "Register the default-component service in Feature(providers=[...]) at "
            "APP, SESSION or REQUEST scope. Native @router.websocket routes accept APP "
            "and SESSION."
        ),
        _DOCS + "23-checks-and-diagnostics.md#websocket-method-dependency-checks",
    ),
    "canon.providers.E003": _Explanation(
        (
            "An HTTP/SSE injected endpoint root is unavailable at its execution "
            "scope, or its declarations cannot be inspected."
        ),
        (
            "An HTTP handler injects an unbound Store, or a typed SSE generator "
            "injects a REQUEST-only resource after HTTP cleanup."
        ),
        (
            "Bind HTTP services through REQUEST scope. In an SSE body inject APP "
            "services or use Inject[Scoped[T]] with .open() for short operations."
        ),
        _DOCS + "23-checks-and-diagnostics.md#http-and-sse-endpoint-dependency-checks",
    ),
    "canon.providers.E004": _Explanation(
        (
            "A WebRTC session, gate or ICE provider injects a service unavailable in "
            "its scope."
        ),
        (
            "A session takes peer: Inject[Peer] but the provider registers Peer at "
            "REQUEST scope."
        ),
        (
            "Register session services at APP or SESSION scope or use "
            "Inject[Scoped[T]] with .open(). Gates and ICE providers also "
            "accept REQUEST scope."
        ),
        _DOCS + "23-checks-and-diagnostics.md#webrtc-dependency-checks",
    ),
    "canon.providers.E005": _Explanation(
        (
            "A feature lifespan injects a service that the prepared container cannot "
            "supply at APP scope, or takes a FastAPI app inside a Worker."
        ),
        (
            "A lifespan accepts worker: Inject[Worker], while Worker is unbound or "
            "bound only at REQUEST scope."
        ),
        (
            "Register the service at APP scope or use Inject[Scoped[T]] and "
            "call .open() inside the lifespan. In a Worker, accept only services."
        ),
        _DOCS + "05-composition.md#feature-lifespans",
    ),
    "canon.providers.E006": _Explanation(
        (
            "An integration binds a dependency already supplied by a feature, another "
            "provider phase or an override."
        ),
        (
            "An integration's final_providers() binds a service already supplied by a "
            "feature."
        ),
        (
            "Remove the duplicate binding or wrap the existing binding with a Dishka "
            "decorator in final_providers(). To allow an application to replace an "
            "integration binding with Application.override(...), declare it in "
            "providers()."
        ),
        _DOCS + "05-composition.md#testing",
    ),
    "canon.providers.E007": _Explanation(
        (
            "A composition middleware injects a service that the prepared container "
            "cannot supply at APP scope, or also receives that argument explicitly."
        ),
        (
            "A middleware accepts routes: Inject[OwnerRoutes], while OwnerRoutes is "
            "unbound or bound only at REQUEST scope."
        ),
        (
            "Register the service at APP scope or use Inject[Scoped[T]] with "
            ".open(). Do not pass an injected parameter to Middleware(...)."
        ),
        _DOCS + "05-composition.md#middleware",
    ),
    "canon.providers.E008": _Explanation(
        (
            "An MCP tool, resource or prompt, or one of its gates, injects a service "
            "that the prepared container cannot supply in a REQUEST scope."
        ),
        (
            "@router.mcp.tool()\nasync def play(config: Inject[Config]) -> str: ...  "
            "# No feature provides Config."
        ),
        (
            "Register the service in Feature(providers=[...]) at APP, SESSION or "
            "REQUEST scope or supply it with a gate in requires=."
        ),
        _DOCS + "12-mcp.md#a-tool",
    ),
    "canon.description.E001": _Explanation(
        (
            "HTTP metadata cannot be described against the composed read-only error "
            "catalog."
        ),
        (
            "A declared HTTP error cannot be resolved from the catalog supplied to "
            "the metadata adapter."
        ),
        (
            "Check declared error instances and the catalog used by the effective "
            "router and gates. Prefer supported raises declarations so composition "
            "can collect the same definitions."
        ),
        _CHECKS,
    ),
    "canon.contracts.E001": _Explanation(
        (
            "OpenAPI contains incompatible HTTP response contracts or security "
            "scheme definitions."
        ),
        (
            "An HTTP error response declares a JSON body that conflicts with its "
            "required application/problem+json contract."
        ),
        (
            "Match response status, media type and schema to the error catalog. "
            "Give conflicting credentials distinct scheme_name values."
        ),
        _CHECKS,
    ),
    "canon.contracts.W001": _Explanation(
        (
            "A raw GET success response has no OpenAPI content declaration, so HTTP "
            "clients may treat it as bodyless."
        ),
        (
            "@router.get('/files/report', response_class=Response) returns PDF bytes "
            "without documenting its media type."
        ),
        (
            "Declare response=CanonResponse.binary('application/pdf') or use "
            "CanonResponse.empty(status=200) for an intentionally bodyless response."
        ),
        _DOCS + "08-file-transfers.md#downloads",
    ),
    "canon.logging.E001": _Explanation(
        (
            "An exclude_success reference matches no operation or job of this process, "
            "or several."
        ),
        "A function is mounted under two prefixes and passed to RequestLogging.",
        "Pass a handler installed once or use a full route template.",
        _DOCS + "16-logging.md#structured-logging",
    ),
    "canon.logging.W001": _Explanation(
        (
            "An exclude_success entry matches no installed route, so no access record "
            "is ever skipped for it."
        ),
        (
            "RequestLogging(exclude_success=['/health']) while the route is mounted "
            "at /api/v1/health."
        ),
        (
            "Use the full route template, including the Application prefix, as shown "
            "in the OpenAPI or OpenRPC document."
        ),
        _DOCS + "16-logging.md#structured-logging",
    ),
}


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fastapi-canon explain",
        description=(
            "Explain built-in diagnostics and migration IDs without importing "
            "application code."
        ),
        epilog=(
            "Examples: CAN003, canon.routing.E002, CANON-030-SKILL-NAME. Codes are "
            "case-sensitive. Exit codes: 0 explained; 2 unknown code or invalid "
            "arguments. Application-defined codes use their own CheckIssue hint."
        ),
    )
    parser.add_argument("code", help="Diagnostic code, structure rule or migration ID")
    parser.add_argument(
        "--format",
        choices=("text", "json"),
        default="text",
        help="Explanation format: text (default) or a versioned JSON object",
    )
    args = parser.parse_args(arguments)
    explanation = _EXPLANATIONS.get(args.code)
    if rule := RULES.get(args.code):
        explanation = _Explanation(
            f"{rule.group.title()} convention. Default severity: {rule.severity}.",
            rule.example,
            rule.repair,
            _DOCS + "25-structure.md",
        )
    if explanation is None:
        message = (
            f"Unknown built-in diagnostic code {args.code!r}; use fastapi-canon "
            "explain --help for supported families and examples. "
            "Application-defined codes use the hint supplied by their check."
        )
        if args.format == "json":
            print(
                json.dumps({"schema_version": 1, "code": args.code, "error": message})
            )
        else:
            print(message, file=sys.stderr)
        return 2
    if args.format == "json":
        print(
            json.dumps(
                {"schema_version": 1, "code": args.code, **asdict(explanation)},
                indent=2,
            )
        )
    else:
        print(f"{args.code}\n\n{explanation.meaning}")
        print(f"\nExample:\n{explanation.example}")
        print(f"\nRepair:\n{explanation.repair}")
        print(f"\nGuide: {explanation.guide}")
    return 0
