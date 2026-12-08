"""
An offline simulator for the map maths: a made-up house, made-up radio, Bermuda's real pipeline.

Nothing here runs Home Assistant. ``world`` makes a house and says what each proxy would hear of
a device at a place; ``pipeline`` feeds that through Bermuda's own filters and position solver;
``run`` scores where the solver puts devices against where they really are.

    .venv/bin/python -m tests.sim.run
"""
