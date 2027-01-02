from dataclasses import dataclass, field
from types import MappingProxyType

from .options import Threshold


@dataclass(frozen=True, slots=True)
class Rule:
    code: str
    example: str
    repair: str
    severity: Threshold = field(default=Threshold.NOTE, kw_only=True)

    @property
    def group(self) -> str:
        return self.code.partition("/")[0]


_RULES = (
    Rule(
        "naming/router-name",
        "jobs_router = Router()",
        "Name the only router in a module router. Alias it on import.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "naming/feature-name",
        "jobs = Feature(name='jobs')",
        "Bind the feature to feature. Import it as jobs in the application.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "naming/background-name",
        "email_background = Background(source=mail)",
        "Name the only background group in a module background.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "naming/module-name",
        "services/scheduling_service.py",
        "Drop the role or feature repeated in the module name, e.g. "
        "services/scheduling.py.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "naming/handler-name",
        "@router.get('/')\ndef list_jobs(): ...  # namespace jobs",
        "Use a short operation name. Pin the public ID before a rename.",
    ),
    Rule(
        "layout/feature-declaration",
        "features/jobs/service.py without a Feature",
        "Declare exactly one module-level Feature in each feature package.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "layout/feature-location",
        "features/jobs/__init__.py defines feature",
        "Declare the Feature in feature.py at the feature root.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "layout/feature-root",
        "features/jobs/service.py",
        "Keep only feature.py and __init__.py at the feature root. Move "
        "implementations into layers.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "layout/feature-layers",
        "features/jobs/handlers/list.py",
        "Use a domain, application, infrastructure or presentation package.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "layout/module-package-conflict",
        "application/service.py and application/services/run.py",
        "Use either one module or the corresponding package for a role.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "layout/empty-layer",
        "domain/ contains only an empty __init__.py",
        "Omit unused layer directories.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/package-initializer",
        "class JobService in __init__.py",
        "Keep the feature initializer empty. Use only imports and __all__ "
        "in nested package initializers.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "layout/generic-module",
        "application/utils.py",
        "Name modules after their responsibility.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/multiple-routers",
        "admin = Router() and public = Router() in the same file",
        "Split feature routers into routers/admin.py and routers/public.py.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/router-location",
        "application/api.py defines a Router",
        "Declare routers in presentation/router.py or presentation/routers/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/provider-location",
        "application/di.py defines a Dishka Provider",
        "Declare providers in provider.py or providers/ under infrastructure "
        "or presentation. Keep presenter wiring in presentation.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/schema-location",
        "presentation/requests.py defines a request model",
        "Keep wire models in presentation/schemas.py or presentation/schemas/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/model-location",
        "domain/entities.py defines an ORM table",
        "Keep database models in infrastructure/models.py or infrastructure/models/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/gate-location",
        "presentation/router.py defines @gate()",
        "Declare access checks in presentation/gates.py or presentation/gates/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/background-location",
        "infrastructure/queue.py defines a Background",
        "Declare background handlers in presentation/background.py or "
        "presentation/backgrounds/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/service-location",
        "presentation/service.py defines JobService",
        "Keep service implementations in application/service.py or "
        "application/services/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "layout/repository-location",
        "presentation/router.py defines SqlJobRepository",
        "Keep repository implementations in infrastructure/repository.py or "
        "infrastructure/repositories/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "errors/unused-error",
        "missing = NotFound(JobMissing) with no references in the source roots",
        "Use the mapping in raises= or on a gate. Review external uses before removal.",
    ),
    Rule(
        "errors/prefer-error-declaration",
        "raise HTTPException(404) in a Canon handler",
        "Map business exceptions with raises=. Use http_statuses= for normalized "
        "HTTP exceptions. If you keep FastAPI's response format with "
        "include_http_exceptions=False, ignore this rule for the affected files.",
    ),
    Rule(
        "errors/prefer-error-preset",
        "Error(error=JobMissing, status=404, code='job_missing')",
        "Use NotFound(JobMissing, code='job_missing') from fastapi_canon.error. "
        "Keep Error for statuses or options without a matching preset.",
    ),
    Rule(
        "errors/mapping-location",
        "missing = NotFound(JobMissing) in service.py",
        "Map public errors in presentation/errors.py or presentation/errors/.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "errors/mapping-namespace",
        "from .errors import NOT_FOUND_ERROR",
        "Drop the _ERROR suffix. Use 'from . import errors' and "
        "raises=[errors.NOT_FOUND].",
        severity=Threshold.WARNING,
    ),
    Rule(
        "errors/exception-location",
        "class JobMissing(Exception) in router.py",
        "Declare business exceptions in domain/errors.py or application/errors.py.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "architecture/layer-import",
        "presentation imports infrastructure.repository",
        "Depend on application services or domain interfaces. Wire their "
        "implementations in feature.py.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "architecture/framework-import",
        "from fastapi import HTTPException in domain",
        "Keep web, persistence and dependency injection frameworks outside "
        "domain and application.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "architecture/composition-import",
        "application imports feature.py",
        "Import the feature from the composition root. Pass dependencies "
        "into services.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "architecture/cross-feature-import",
        "from app.features.users.infrastructure.repository import SqlUsers",
        "Import a name listed in __all__ from the other feature's domain, "
        "application or presentation package. Keep infrastructure private. "
        "Slices under platform/ also share names from infrastructure.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "architecture/platform-import",
        "platform/storage imports app.features.sessions.domain",
        "Keep slices under platform/ independent of features. Move the code "
        "into the feature or let the feature implement a port of the slice.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "architecture/unsliced-import",
        "a feature imports app.shared.storage or app.env",
        "Move the code into the feature that uses it, or into a slice under "
        "platform/ when several slices share it. Keep only the composition "
        "root outside features/ and platform/.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "architecture/layer-cycle",
        "service imports ports, which imports service",
        "Break the import cycle by extracting a contract.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "settings/prefer-canon-settings",
        "class AppSettings(pydantic_settings.BaseSettings): ...",
        "Inherit from fastapi_canon.integrations.settings.Settings to register "
        "secrets for log redaction and hide inputs in validation messages.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "routing/service-orchestration",
        "if (await validate(report)).valid:\n    await publish(report)",
        "Move dependent application calls into one use case. Keep request "
        "conversion and presentation in the handler. Independent calls and "
        "stream control alone do not trigger this warning.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "routing/contract-in-router",
        "class Request(BaseModel) alongside router = Router()",
        "Import wire models and error mappings from schemas and errors.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "routing/prefer-canon-router",
        "router = APIRouter()",
        "Use fastapi_canon.Router for feature endpoints.",
    ),
    Rule(
        "routing/mcp-binding",
        "@router.mcp.tool()",
        "Bind mcp = router.mcp and use mcp.tool(), mcp.prompt() or mcp.resource(uri).",
        severity=Threshold.WARNING,
    ),
    Rule(
        "routing/prefer-decorator",
        "router.post('/jobs')(create) or router.add_api_route('/jobs', create)",
        "Put @router.post('/jobs') above the handler.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "routing/missing-parameter-annotation",
        "@router.get('/{job_id}')\nasync def get(job_id) -> Job: ...",
        "Give each handler parameter a concrete type, e.g. job_id: int.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "routing/missing-return-annotation",
        "@router.get('/')\nasync def get(): ...",
        "Annotate the operation result, e.g. async def get() -> JobResponse.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "routing/pydantic-return-model",
        "@router.get('/')\nasync def get() -> dict[str, str]: ...",
        "Annotate JSON results with a Pydantic model or a list of models, "
        "e.g. Job or list[Job].",
        severity=Threshold.ERROR,
    ),
    Rule(
        "routing/undeclared-extra-fields",
        "class CreateJob(BaseModel):\n    title: str  # a body with 'titel' passes",
        "Set model_config = ConfigDict(extra='forbid') on the request model or "
        "its base class to answer unknown fields with 422. Set extra='ignore' "
        "for payloads you do not control.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "routing/prefer-requires",
        "dependencies=[Depends(signed_in)] where signed_in is a Canon gate",
        "Use requires=signed_in to declare access checks on the router or operation.",
    ),
    Rule(
        "routing/prefer-empty-response",
        "return Response(status_code=204)",
        "Declare response=CanonResponse.empty(), annotate -> None and omit "
        "the bare response.",
    ),
    Rule(
        "routing/prefer-buffered-body",
        "data = b''.join([chunk async for chunk in video])",
        "Annotate a size-limited body as Annotated[bytes, BinaryBody('video/webm')]. "
        "Keep AsyncIterator[bytes] to process chunks as they arrive.",
    ),
    Rule(
        "routing/undocumented-response-header",
        "return Response(data, headers={'Content-Disposition': name})",
        "Declare the header on the response contract, e.g. "
        "CanonResponse.binary('video/mp4', headers=['Content-Disposition']).",
        severity=Threshold.WARNING,
    ),
    Rule(
        "injection/direct-repository-access",
        "def get(jobs: Inject[JobRepository]): ...",
        "Inject an application service into the handler. Give the service the "
        "repository, including when its contract lives in domain.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "injection/excess-application-services",
        "def approve(jobs: Inject[JobService], notify: Inject[Notify]): ...",
        "Consider one application use case for this handler. Distinct application "
        "classes named *Service or defining __call__, execute, run or handle "
        "count. Presenters and ordinary data objects do not.",
        severity=Threshold.WARNING,
    ),
    Rule(
        "injection/prefer-inject",
        "service: JobService = Depends(JobService)",
        "Register the service with a provider and use service: Inject[JobService].",
    ),
    Rule(
        "injection/manual-service-construction",
        "service = JobService() in a handler",
        "Receive the service through Inject[JobService].",
    ),
    Rule(
        "injection/prefer-static-provider",
        "@provide\ndef jobs(self, repo: Repo) -> Jobs: return Jobs(repo)",
        "Use jobs = provide(Jobs) when the constructor already declares the "
        "same dependencies. Add provides= to register an interface.",
    ),
    Rule(
        "redundancy/status-code",
        "@router.get('/', status_code=200)",
        "Omit a repeated default HTTP 200 status.",
    ),
    Rule(
        "redundancy/response-model",
        "@router.get('/', response_model=Job)\ndef get() -> Job: ...",
        "Let Canon infer the identical model from the return type.",
    ),
    Rule(
        "redundancy/response-class",
        "@router.get('/', response_class=JSONResponse)",
        "Omit response_class when the route already uses that class by default.",
    ),
    Rule(
        "redundancy/operation-id",
        "operation_id='jobs.get' on get in namespace jobs",
        "Omit the derived ID unless it intentionally pins a public name.",
    ),
    Rule(
        "redundancy/gate",
        "@router.get('/', requires=signed_in) with the same router gate",
        "Keep a shared gate on the router.",
    ),
    Rule(
        "redundancy/error",
        "@router.get('/', raises=[missing]) with the same router error",
        "Keep the shared mapping on the router.",
    ),
    Rule(
        "redundancy/shared-raises",
        "raises=[errors.UNAVAILABLE] on every operation of a router",
        "Declare Router(raises=[errors.UNAVAILABLE]) and drop the mapping from "
        "each operation.",
    ),
    Rule(
        "redundancy/path-prefix",
        "@router.get('/jobs'), @router.post('/jobs') and @router.get('/jobs/{id}')",
        "Declare Router(prefix='/jobs') and keep '', '' and '/{id}' on the operations.",
    ),
    Rule(
        "redundancy/transport-raises",
        "the same raises=[errors.INVALID, errors.MISSING] on two transports of "
        "one handler",
        "Drop the errors from @mcp.tool, which takes them from the route. For "
        "other transports bind _CREATE_ERRORS = (errors.INVALID, errors.MISSING) "
        "and use raises=_CREATE_ERRORS on both.",
    ),
    Rule(
        "redundancy/raises-group",
        "raises=[errors.INVALID, errors.MISSING] on three handlers of a router",
        "Bind _ITEM_ERRORS = (errors.INVALID, errors.MISSING) and use "
        "raises=_ITEM_ERRORS.",
    ),
    Rule(
        "composition/unregistered-router",
        "router = Router() outside every routers= and include=",
        "Register the router on its feature or include it from a parent router.",
        severity=Threshold.ERROR,
    ),
    Rule(
        "composition/unregistered-provider",
        "class JobProvider(Provider) absent from providers=",
        "Add the provider to the feature's providers.",
    ),
    Rule(
        "composition/unregistered-table",
        "class JobModel(SQLModel, table=True) absent from Tables(...)",
        "Register the model with Feature(..., integrations=[Tables(JobModel)]).",
    ),
    Rule(
        "composition/unregistered-feature",
        "feature = Feature(name='jobs') absent from features=",
        "Pass the feature to Application or Worker. Verify installation "
        "with check composition.",
    ),
    Rule(
        "composition/unregistered-background",
        "background = Background(...) absent from background=",
        "Add the background group to Application or Worker.",
    ),
)
_BY_CODE = {rule.code: rule for rule in _RULES}
RULES = MappingProxyType(_BY_CODE)
GROUPS = frozenset(rule.group for rule in _RULES)
