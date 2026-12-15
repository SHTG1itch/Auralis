# Local data

Auralis runs offline. The Windows audio engine opens only the chosen output, the microphone selected for an approved room sweep, or the explicitly selected virtual cable input. Auralis does not change the Windows default device or install an audio driver.

The desktop uses `%LOCALAPPDATA%\Auralis\library.sqlite3` for curve samples and provenance, endpoint associations, room geometry, portable preset data, listening notes and A/B decisions. Trial history is scoped to an endpoint and listening context. Reset that history from Preferences. Remove device mappings from Devices and stored reference or room curves from their respective screens. To remove the whole library, exit Auralis and delete the database. Files a user separately exports or imports are managed by that user.

An authorized sweep keeps microphone samples in memory while deriving its impulse and response. Saving the measurement saves the derived frequency response. Local playback streams media in finite blocks. A short listening excerpt is kept in memory while a trial is active. Diagnostics keep a bounded in-memory session log without audio samples.

Spotify account linking and data access are disabled. Favorite artists or genres entered by the user remain listening notes and are excluded from model fitting. The preference learner uses independent choices within the selected label. [Spotify Developer Policy](https://developer.spotify.com/policy)
