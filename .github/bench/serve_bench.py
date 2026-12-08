"""T-709 bench: start an INSTALLED Takeoff Pal build under the journeys harness (Estimator journeys/lib/serve.py: its
license and diagnostics stubs, no network, per-run app data), or, when the build's launcher starts its own window
(`--app-window`, the AFTER builds), start that window exactly as the installed build does: its own launch script.

    <build python> serve_bench.py <estimator checkout> <build app folder> <serve.py arguments...>

The build's launcher starts its window as `sys.executable <this file> --app-window ...` (sys.argv[0] is this file); the
window finds the build's app folder in ESTIMATOR_APP_ROOT, which it inherits. Nothing here changes the app."""
import os
import runpy
import sys
from pathlib import Path

if '--app-window' in sys.argv:
    app = Path(os.environ['ESTIMATOR_APP_ROOT'])
    launch = next((p for p in (app / 'launch.pyc', app / 'launch.py') if p.is_file()), None)
    if launch is None:  # a source checkout (ESTIMATOR_APP_ROOT = the repository): its launcher, as `-m` would run it
        sys.path[:0] = [str(app / 'src')]
        from estimator.application.launcher import main
        sys.exit(main(sys.argv[1:]))
    sys.argv = [str(launch), *sys.argv[1:]]
    runpy.run_path(str(launch), run_name='__main__')
else:
    estimator, app = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    os.environ['ESTIMATOR_APP_ROOT'] = str(app)
    serve = estimator / 'journeys' / 'lib' / 'serve.py'
    module = runpy.run_path(str(serve), run_name='serve_bench_module')
    sys.argv = [str(Path(__file__).resolve()), *sys.argv[3:]]
    sys.exit(module['main']())
