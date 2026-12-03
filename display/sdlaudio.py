"""SDL settings that must be in place before pygame starts its sound.

The name of the game in the system's sound settings (SDL 2 and SDL 3
hints).  SDL's own choice of audio backend is left alone.

Why this is a module of its own, and not in snd_pygame.Sound.__init__:
SDL reads these settings once, when its audio starts, and with the
pygame display driver that happens before the sound driver exists:
dpy_pygame calls pygame.init(), which also starts pygame.mixer.  So the
settings must be in the environment before pygame starts, whichever of
dpy_pygame or snd_pygame is imported first; both call setup() at import
time.
"""

import os


def setup():
    os.environ.setdefault('SDL_AUDIO_DEVICE_APP_NAME', "The Bub's Brothers")
    os.environ.setdefault('SDL_APP_NAME', "The Bub's Brothers")
