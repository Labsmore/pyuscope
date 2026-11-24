"""
Pre /api/v1 JSON API (was uscope/script/webserver_common.py), used by
examples/web_example.py. Deprecated: kept for one release

Always HTTP 200 with the result in the body: {"status": <code>, "data": ...}
GET requests move the stage
"""

from uscope.web.events import is_idle, json_safe
from uscope import version

from fastapi import APIRouter, Request
from http import HTTPStatus
from io import BytesIO
import base64
import json
import traceback

router = APIRouter()


def get_session(request):
    return request.app.state.web.session


def legacy_route(path):
    """
    Plain def: runs in the thread pool
    func(session, request, **path_params) returns the body
    """

    def decorator(func):
        # Not functools.wraps(): FastAPI would read func's signature
        def wrapper(request: Request):
            try:
                ret = func(get_session(request), request,
                           **request.path_params)
            except Exception as e:
                traceback.print_exc()
                ret = {
                    'status': HTTPStatus.INTERNAL_SERVER_ERROR,
                    'error': f"{type(e)}: {e}"
                }
            return json_safe(ret)

        router.add_api_route(path,
                             wrapper,
                             name=func.__name__,
                             methods=["GET", "POST"],
                             include_in_schema=False)
        return func

    return decorator


def arg_bool(request, name, default):
    val = request.query_params.get(name)
    if val is None:
        return default
    return bool(int(val))


def axes_args(request):
    ret = {}
    for axis in "xyz":
        val = request.query_params.get("axis." + axis)
        if val is not None:
            ret[axis] = float(val)
    return ret


def ok(data=None):
    ret = {'status': HTTPStatus.OK}
    if data is not None:
        ret['data'] = data
    return ret


@legacy_route('/get/position')
def position(session, request):
    return {
        'data': session.motion_thread.get_pos_cache(),
        'status': HTTPStatus.OK,
    }


@legacy_route('/run/move_absolute')
def move_absolute(session, request):
    pos = axes_args(request)
    session.motion.check_valid_position(pos)
    session.motion_thread.move_absolute(pos,
                                        block=arg_bool(request, "block", True))
    return ok()


@legacy_route('/run/move_relative')
def move_relative(session, request):
    session.motion_thread.move_relative(axes_args(request),
                                        block=arg_bool(request, "block", True))
    return ok()


@legacy_route('/get/system_status')
def system_status(session, request):
    return ok(session.microscope.system_status_ts())


@legacy_route('/get/is_idle')
def get_is_idle(session, request):
    return ok(is_idle(session.microscope.system_status_ts()))


@legacy_route('/get/pyuscope_version')
def pyuscope_version(session, request):
    return ok(version.get_meta())


@legacy_route('/get/objectives')
def objectives(session, request):
    return ok(session.microscope.get_objectives().get_full_config())


@legacy_route('/get/active_objective')
def active_objective(session, request):
    return ok(session.get_active_objective())


@legacy_route('/set/active_objective/{objective}')
def active_objective_set(session, request, objective):
    if objective not in session.microscope.get_objectives().names():
        session.log(f"WARNING: objective '{objective}' not found")
        return {'status': HTTPStatus.BAD_REQUEST}
    session.set_active_objective(objective)
    return ok()


@legacy_route('/get/imager/imager/get_disp_properties')
def imager_get_disp_properties(session, request):
    return ok(session.microscope.imager_ts().get_properties())


@legacy_route('/get/imager/disp_property/{name}')
def imager_get_disp_property(session, request, name):
    return ok(session.microscope.imager_ts().get_property(name))


@legacy_route('/set/imager/disp_properties')
def imager_set_disp_properties(session, request):
    properties = {}
    for k, v in request.query_params.items():
        # JSON literals: 18, 1.5, true. The imager coerces to the property type
        try:
            properties[k] = json.loads(v)
        except ValueError:
            properties[k] = v
    session.microscope.imager_ts().set_properties(properties)
    return ok()


@legacy_route('/run/autofocus')
def autofocus(session, request):
    session.image_processing_thread.auto_focus(
        objective_config=session.objective_config(),
        block=arg_bool(request, "block", True))
    return ok()


@legacy_route('/get/subsystem_functions')
def subsystem_functions(session, request):
    return ok(session.microscope.subsystem_functions_serialized())


@legacy_route('/run/subsystem/{subsystem}/{function}')
def subsystem_function(session, request, subsystem, function):
    kwargs = dict(request.query_params.items())
    subsystem_ = session.microscope.subsystems[subsystem]
    subsystem_.function_parse_serialized(function, kwargs)
    subsystem_.function_ts(function, kwargs)
    return ok()


@legacy_route('/run/wait_imaging_ok')
def wait_imaging_ok(session, request):
    session.microscope.kinematics.wait_imaging_ok()
    return ok()


@legacy_route('/get/image')
def get_image(session, request):
    if arg_bool(request, "wait_imaging_ok", True):
        session.microscope.kinematics.wait_imaging_ok()
    mode = "raw" if arg_bool(request, "raw", False) else "processed"
    format_ = request.query_params.get("format", "JPEG")
    pil_image = session.microscope.imager_ts().get_by_mode(mode=mode).image
    buffered = BytesIO()
    pil_image.save(buffered, format=format_)
    return ok({
        "format": format_,
        "base64": base64.b64encode(buffered.getvalue()).decode('ascii'),
    })
