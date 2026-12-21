package com.clearstream.android.player

import android.content.Context
import android.media.MediaCodecList
import android.net.Uri
import android.os.Build
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.MimeTypes
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.datasource.HttpDataSource
import androidx.media3.datasource.okhttp.OkHttpDataSource
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.SeekParameters
import androidx.media3.exoplayer.hls.HlsMediaSource
import androidx.media3.exoplayer.source.DefaultMediaSourceFactory
import com.clearstream.android.BuildConfig
import com.clearstream.android.Graph
import com.clearstream.android.api.ApiClient
import com.clearstream.android.api.ApiException
import com.clearstream.android.api.AudioTrack
import com.clearstream.android.api.Downloading
import com.clearstream.android.api.HlsSession
import com.clearstream.android.api.MediaItem as Media
import com.clearstream.android.api.PlaybackInfo
import com.clearstream.android.api.SubtitleTrack
import com.clearstream.android.greedy.FeedException
import com.clearstream.android.greedy.GreedyDataSource
import com.clearstream.android.greedy.GreedyFeed
import com.clearstream.android.greedy.VodPlan
import com.clearstream.android.greedy.filmKey
import com.clearstream.android.greedy.sessionParams
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** What the user asked to play, with what the player shows about it. */
data class PlayRequest(
    val media: Media,
    val title: String,
    val subtitle: String? = null,
    val artwork: String? = null,
    val seriesId: String? = null,
    val season: Int? = null,
    val episode: Int? = null,
    /** Seconds to start at; null resumes from the saved point. */
    val startAt: Double? = null,
    val autoplayed: Int = 0,
    /** Day 9 follow-up: the soundtrack chosen in the last episode, carried by Next ([AudioCarry]); null: the default. */
    val audio: AudioWant? = null,
    /** D11-2: the point the card or title page showed; stands in for the server's only when asking it fails ([StartPoint]). */
    val known: com.clearstream.android.api.Position? = null,
    /** Day 13 (D12-17): the title page's words for the show's next episode still downloading ([EndCard.onItsWay]). */
    val onItsWay: String? = null,
)

/** [downloading]: Day 16 (D16-1, [statusNext]): still downloading; it plays what has arrived (the server's `media_id`). */
data class NextUp(val season: Int, val episode: Int, val title: String, val mediaId: Long, val downloading: Boolean = false)

enum class Mode { VOD, EVENT, DIRECT }

data class PlayerState(
    val active: Boolean = false,
    val request: PlayRequest? = null,
    val loading: Boolean = false,
    val note: String? = null,
    /** Said over the picture for a few seconds whether or not the controls show (this start stopped another screen). */
    val notice: String? = null,
    val error: String? = null,
    val position: Double = 0.0,
    val duration: Double = 0.0,
    val playing: Boolean = false,
    val buffering: Boolean = false,
    val ended: Boolean = false,
    /** Day 12: at a real end of this load and still in the ended state ([EndCard]): the end card shows. */
    val atEnd: Boolean = false,
    val confirmNext: Boolean = false,
    val greedy: Boolean = false,
    val mode: Mode = Mode.VOD,
    val cached: List<ClosedFloatingPointRange<Double>> = emptyList(),
    val storedFragments: Int = 0,
    val totalFragments: Int = 0,
    val storageFull: Boolean = false,
    val audioTracks: List<AudioTrack> = emptyList(),
    val audio: Int = 0,
    val subtitleTracks: List<SubtitleTrack> = emptyList(),
    val subtitle: String? = null,
    val next: NextUp? = null,
    /** Day 16 (D16-1, D16-2): the words for the episode right after this one (`next_status`, [statusNext]); null: none. */
    val nextWords: String? = null,
    /** Day 19 ([EndCard.upNextLeft]): where the server found this file's closing credits (s), once asked near the end. */
    val creditsAt: Double? = null,
    /** D19-2 ([NextFetch]): the next episode is being asked for (Up next, Next): the words the end card says meanwhile. */
    val nextWait: String? = null,
    val speed: Float = 1f,
    val videoAspect: Float = 16f / 9f,
    val firstFrameMs: Long? = null,
    val lastSeekMs: Long? = null,
    /** Its encoder stopped twice near here (day 6): [error] says "This copy is damaged around …", with a way out. */
    val damagedAt: Double? = null,
    /** Day 8: the screen limit's card words while [error] is them: "Play here instead" ([ScreensCard.shows]). */
    val takeBack: String? = null,
    /** Day 8: the take-back's ask is on its way (the button waits). */
    val takingBack: Boolean = false,
    /** Day 8: why the last "Play here instead" didn't work, under the card's words. */
    val said: String? = null,
    /** Day-8 review: where "Play here instead" starts: where the refused ask wanted to start ([ScreensCard.card]). */
    val takeBackAt: Double = 0.0,
    /** Day 9: where Try again starts while [retryFor] is the error showing: the failed load's point ([Retry]). */
    val retryAt: Double? = null,
    val retryFor: String? = null,
)

/**
 * Plays library files through the server's full-timeline VOD HLS session with the greedy cache.
 *
 * One [ExoPlayer] lives for the whole app (the media session and notification use it too). For each film:
 * playback-info + saved position → `/hls?native_vod=true` → the playlist → a [GreedyFeed] that downloads the
 * film into storage in order → ExoPlayer reads every fragment through [GreedyDataSource].
 */
@OptIn(UnstableApi::class)
class PlaybackController(private val context: Context, private val graph: Graph) {
    private val api get() = graph.api
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val _state = MutableStateFlow(PlayerState())
    val state: StateFlow<PlayerState> = _state

    @Volatile private var feed: GreedyFeed? = null
    private var session: HlsSession? = null
    private var info: PlaybackInfo? = null
    private var force = false
    private var hevc = false
    private var loadJob: Job? = null
    private var recoverJob: Job? = null
    private var tickJob: Job? = null
    private var pressedAt = 0L
    private var seekStartedAt = 0L
    // Day 12: the NAS's start limit (StartPacer). D15-1: the TV's presses in a burst wait longer (BURST_QUIET_MS).
    private val pacer = StartPacer({ SystemClock.elapsedRealtime() },
        burstQuietMs = if (graph.isTv) StartPacer.BURST_QUIET_MS else StartPacer.QUIET_MS)
    private var seekStored = false
    private var lastSaved = 0L
    private var recoveries = mutableListOf<Long>()
    private var lastInputMs = 0L
    private var unattended = 0
        set(value) {
            field = value
            if (value == 0) presses++ // D16b-1: a press since the hand-over makes a session stop a real one (Handover)
        }
    private var presses = 0L
    // D16b-1 (Handover): when the app last set a new source (load), the presses then, and that source's first frame.
    private var changedAt: Long? = null
    private var changedPresses = 0L
    private var changedFrameAt: Long? = null
    // Day 17 (Handover.holdNotification): from the app's own stop for a new source until that source is set; read by
    // PlaybackService on the main thread.
    private var heldAt: Long? = null
    private var eventOffset = 0.0
    private var onChangePosted = false
    private var replacedNote: String? = null // the server's `replaced` words for the session being started
    private var noticeJob: Job? = null
    private var lastBeat = 0L
    private var beating = false
    private var encoderStop: Double? = null // where the session's encoder last stopped (day 6), in film time
    private var encoderNote: String? = null // its words while the film starts again at that point (or "Ready. Paused…")
    private var sound: String? = null // "other"/"silent": the conversion couldn't read the sound (day 6)
    private var soundNoted: String? = null // said once a viewing for each
    private var audioWant: AudioWant? = null // day 9 follow-up: the soundtrack chosen in this run of episodes
    private var audioNote: String? = null // "This episode has no Spanish soundtrack…", said once it plays
    @Volatile private var itemAudio = 0 // Day 25 (AudioSwitch.Output): the item's soundtrack, read on the loading thread
    private var heardAudio: Int? = null // Day 25: the soundtrack the player last listed as selected, for its log line
    private val damageReported = HashSet<Int>() // the damage card's spots sent to library health this viewing (day 7)
    private var freshStart = false // the next load plays by itself (a new viewing, Try again, Skip ahead): PauseKept
    private var viewing = 0L // counts viewings (play, stop): an answer for one the viewer left starts nothing (day 8)
    private var loads = 0L // day 13 review: counts loads; a session for one a newer load replaced is ended (SessionHandover)
    // Where the last load asked to start: a refused load's card starts there (failed), and so does Try again (day 9,
    // Retry). Null until this viewing's first load: a start that failed before it has no point of its own.
    private var loadAt: Double? = null
    // D17-1 (Handover.againAt): a load began and its source isn't set yet: Play after an outside stop starts at loadAt.
    private var loadPending = false
    // D9-3: the server's clock minus this device's, from its last `server_time`; null until one came this run (R10-4).
    // D11-9: kept against the elapsed clock (ServerClock.Anchor), so a change of this device's clock doesn't stale it.
    @Volatile private var serverClock: com.clearstream.android.api.ServerClock.Anchor? = null

    /**
     * The server's clock minus this device's (s): from its last `server_time` (D9-3), else, day 11, from the `Date`
     * header of its last answer ([com.clearstream.android.api.ApiClient.dateOffset]), else null: nothing heard yet.
     */
    private fun knownOffset(): Double? = serverClock?.offset() ?: api.dateOffset

    /** [knownOffset], or 0 while nothing has been heard (D9-3's resume rule and the title page use it). */
    val clockOffset: Double get() = knownOffset() ?: 0.0
    private var renewing = false // D9-2: a quiet new session for a gone one is on its way
    private var renewRefused = false // D9-2: the server refused one this viewing: no new ask every heartbeat
    @Volatile private var flushing = false // D9-3: unsent points on their way
    private var away = false // day 10: the app is in the background (MainActivity.onStop until onStart)
    private var parkedFor: String? = null // day 10: the session this leave parked (Leave.parks)
    private var backAt: Long? = null // day 10: when the app came back (elapsed realtime), for the leave's words
    private var finished = false // day 11: this load reached a real end (Replay.realEnd): leaving it is Replay
    private var nextAskedAt = 0L // D16-1: when the next episode's word was last asked (EndCard.asksAgain)
    // Native credits (docs/NATIVE-CREDITS.md): this viewing's asks for the credits (EndCard.asksCreditsNow).
    private var creditsDone = false // a terminal answer came (EndCard.creditsTerminal): no more asks this viewing
    private var creditsAsks = 0 // asks started this viewing (EndCard.CREDITS_MAX_ASKS)
    private var creditsAskedAt: Long? = null // when the last ask started (elapsed realtime)
    private var creditsJob: Job? = null // the ask on its way: one at a time
    private var creditsViewing = 0 // play() moves it on: an answer for an earlier viewing is dropped
    private var nextJob: Job? = null // D19-2: the next episode's ask (playNext), asked again until it answers
    private var playOnJob: Job? = null // D19-7: Play after a pause, asking the server's point first (PlayOn)
    private var pausedAt: Long? = null // D19-7: when the film stopped playing (elapsed realtime); null: playing
    private var pausedSec = 0.0 // D19-7: the same moment in this device's clock (epoch s), as the pause's save is stamped
    private var replaying = false // day 11: a replay's load is on its way: position() is still the old load's
    // D11-6: the event playlist the player reads with an `#EXT-X-START` line, so the load starts where it was asked.
    @Volatile private var eventStart: EventStart.Target? = null
    private var edge: Double? = null // D11-8: how far a file still downloading can be played (film s); null: no limit
    private var atEdge = false // D11-8: paused (or stopped) there, saying so; Play goes on only once it has moved
    private var edgeHeardAt = 0L // D12-11: when the edge was last heard (an answer, or an ask that got none; elapsed realtime)
    private var edgeAskingSince: Long? = null // D12-11: an ask for the edge on its way since then (elapsed realtime)
    private var edgeMotion: Downloading? = null // day 22: the last answer's download (its speed, arriving), for the words
    private var edgeUnknown = false // day 22: the last answer's NAS couldn't ask its download client (download_unknown)
    private var openedUnknown = false // day 22 review A2: the first answer didn't know and gave no download figures
    private var unknownStopAsk: Job? = null // day 22 review A2: an encoder stop's one ask before deciding
    private var playOnAt: Long? = null // D14-3: the last stuck playlist played on in its session (elapsed realtime)
    private var playOnSpot: Double? = null // day 14 review: where that play-on put the picture (film s)
    // D11-2: the file of this viewing when its start knew no point (StartPoint.pick): its points are blind until one is
    // cleared against the server's point (clearToSend).
    @Volatile private var blindMedia: Long? = null
    // Day 11 review (D11-16): the media session stopped the player from outside the app; Play starts again (playAgain).
    private var stoppedOutside = false
    private var decoderRetried: String? = null // day 13 (D12-13): the decoder failure behind the conversion, until reported
    private var takenJob: Job? = null // day 13: the screens card's asks while it shows (ScreensCard.askAgain)

    init {
        // Day 13 (docs/PLAY-NOW.md "Day 13: apps" item 2; the web player's U12-6): while the screen limit's card shows
        // (ScreensCard.shows), the NAS is asked again every 12 s, so a screen that went quiet or stopped meanwhile is
        // said ("Your NAS hasn't heard from it since 03:09"). New words only (ScreensCard.refreshed). The asks stop
        // when the card goes or the viewing ends.
        scope.launch {
            _state.map { ScreensCard.shows(it) }.distinctUntilChanged().collect { shows ->
                takenJob?.cancel()
                takenJob = null
                if (!shows) return@collect
                val mine = viewing
                takenJob = scope.launch {
                    ScreensCard.askAgain({ viewing == mine && ScreensCard.shows(_state.value) }, { takenWords() }) { words ->
                        _state.update { ScreensCard.refreshed(it, words) ?: it }
                    }
                }
            }
        }
    }

    // D11-6: the event playlist gets its start line (EventStart); everything else passes through.
    private val data = EventStart.Factory({ eventStart }, GreedyDataSource.Factory({ feed }, OkHttpDataSource.Factory(graph.api.http)))

    val player: ExoPlayer = ExoPlayer.Builder(context, SubtitleSwitch.Renderers(context))
        .setLoadControl(
            // Fragments come from storage or one at a time from the NAS: start as soon as 1 s is buffered.
            DefaultLoadControl.Builder().setBufferDurationsMs(15_000, 50_000, 1_000, 2_000).build(),
        )
        .setMediaSourceFactory(
            // Day 24 P0 (SubtitleSwitch.Sources): every subtitle track attached, each loaded only once chosen.
            SubtitleSwitch.Sources(
                // Day 23 (PlayThrough): a NAS back while the buffer plays is asked again within 2 s, not 5 s.
                // Day 25 (AudioSwitch.Extractors): every soundtrack of a fragment gets its own track.
                AudioSwitch.Sources(
                    DefaultMediaSourceFactory(data).setLoadErrorHandlingPolicy(PlayThrough.Policy()),
                    HlsMediaSource.Factory(data).setExtractorFactory(AudioSwitch.Extractors({ itemAudio }))
                        .setLoadErrorHandlingPolicy(PlayThrough.Policy()),
                ),
                SubtitleSwitch.Fetch(data) { track, on -> scope.launch { subtitleWait(track, on) } },
                SubtitleSwitch.TextPolicy(),
            ),
        )
        .setAudioAttributes(
            AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(),
            /* handleAudioFocus = */ true,
        )
        .setHandleAudioBecomingNoisy(true)
        .setSeekBackIncrementMs(10_000)
        .setSeekForwardIncrementMs(10_000)
        .setWakeMode(C.WAKE_MODE_NETWORK)
        .build()
        .apply {
            addListener(Events())
            addAnalyticsListener(PlayLog) // D16-3: what moved the picture, in logcat
            // Fragments are independent (see GreedyDataSource.playerPlaylist): land on the nearest fragment start.
            setSeekParameters(SeekParameters.CLOSEST_SYNC)
        }

    private inner class Events : Player.Listener {
        override fun onRenderedFirstFrame() {
            if (changedFrameAt == null) changedFrameAt = SystemClock.elapsedRealtime() // D16b-1 (Handover)
            if (pressedAt > 0) {
                val ms = SystemClock.elapsedRealtime() - pressedAt
                pressedAt = 0
                Log.i(METRIC, "first_frame ms=$ms media=${_state.value.request?.media?.id} stored=${feed?.storedCount ?: 0}$stages")
                _state.update { it.copy(firstFrameMs = ms, loading = false, note = null) }
                reportStart()
            } else if (decoderRetried != null) {
                reportStart() // day 13 (D12-13): the conversion's first picture after a failure mid-film, reported too
            }
            _state.update(Spinner::shown) // every load's first frame, not only the first start's (day 7)
            // D11-8: a reload's picture is back and goes on: "Reconnecting…" (or busy) is over. Only the first start's
            // frame cleared it, so the words stayed over the film, and after its end.
            if (EventEdge.noteOver(player.playWhenReady, recoverJob?.isActive == true, atEdge)) {
                encoderNote = null
                _state.update { it.copy(note = null) }
            }
            replacedNote?.let { text ->
                replacedNote = null
                showNotice(text)
            }
            soundDue()
        }

        override fun onPlaybackStateChanged(playbackState: Int) {
            if (playbackState == Player.STATE_READY && seekStartedAt > 0) {
                val ms = SystemClock.elapsedRealtime() - seekStartedAt
                seekStartedAt = 0
                Log.i(METRIC, "seek ms=$ms stored=$seekStored to=${"%.1f".format(position())}")
                _state.update { it.copy(lastSeekMs = ms) }
            }
            if (playbackState == Player.STATE_ENDED) onEnded()
            // D11-7b: the media session's Play at the end is caught in its ended state (SessionPlayer), not guessed here.
            // A reload is ready and stays paused (U6-1): no spinner, and its loading words say it is ready instead. Not
            // at the download edge, whose words stay (D11-8).
            if (playbackState == Player.STATE_READY && !player.playWhenReady && pressedAt == 0L && !atEdge) {
                val text = PauseKept.readyNote(_state.value.note, position())
                if (text != null) encoderNote = text // cleared, as its encoder's words were, when the picture plays
                _state.update { it.copy(loading = false, note = text) }
            }
            refresh()
        }

        // Day 10: paused from the notification or lock screen while the app is away (or as Picture in Picture closes):
        // parked then. Played from there: the held feed goes on, and its next request revives the session.
        override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
            // D17-1: the system's pauses (a call, headphones out) during a load are kept. Not the app's own togglePlay: its
            // button shows Play while loading (nothing plays yet), and its flip of playWhenReady would then keep a pause
            // the viewer never asked for. The session's Pause comes through SessionPlayer.pause.
            if (!playWhenReady && Handover.systemPause(reason)) pausedWhileLoading()
            if (!playWhenReady && away) park()
            if (playWhenReady) {
                parkedFor = null
                feed?.takeIf { it.isHeld }?.hold(false)
            }
        }

        override fun onIsPlayingChanged(isPlaying: Boolean) {
            // D19-7 (PlayOn): when it stopped, stamped as the save below is; a later Play asks the server's point.
            pausedAt = if (isPlaying) null else pausedAt ?: SystemClock.elapsedRealtime().also { pausedSec = nowSec() }
            if (!isPlaying) saveSoon(force = true)
            if (isPlaying) {
                _state.update(Spinner::shown)
                encoderNote?.let { text -> // started again after its encoder stopped: the picture is back
                    encoderNote = null
                    _state.update { if (it.note == text) it.copy(note = null) else it }
                }
                soundDue()
            }
            refresh()
        }

        // Day 24 P0: the tracks are listed; the chosen one by its id if the first selection landed on another.
        override fun onTracksChanged(tracks: androidx.media3.common.Tracks) {
            SubtitleSwitch.settle(player, _state.value.subtitleTracks, _state.value.subtitle)
            if (!everyAudio()) return
            AudioSwitch.settle(player, _state.value.audio) // Day 25: the same for the soundtrack
            val playing = AudioSwitch.selected(tracks)
            if (playing != heardAudio) Log.i(PlayLog.TAG, "audio track a$playing selected at=${player.currentPosition}")
            heardAudio = playing
        }

        override fun onVideoSizeChanged(videoSize: VideoSize) {
            if (videoSize.width > 0 && videoSize.height > 0) {
                _state.update { it.copy(videoAspect = videoSize.width * videoSize.pixelWidthHeightRatio / videoSize.height) }
            }
        }

        override fun onPlayerError(error: PlaybackException) {
            Log.w(TAG, "player error ${error.errorCodeName}", error)
            val at = position()
            if (feed?.isDead == true) return // recovery is already bringing a new session
            if (stoppedBy(error) != null) return restartStopped(at) // another screen took it: no "Reconnecting…"
            // D11-8: a file still downloading, at how far it can be played: the playlist stopped growing, or the new
            // session's has nothing yet (503). No "Reconnecting…" and no new session every ~37 s: the edge's words.
            // Day 11 review (D11-15): a fragment fetched ahead and cut short there ("Invalid NAL length") is the edge too.
            // Day 14 (D14-3): a stuck playlist (PlaylistStuckException) on a file still downloading is the edge too.
            if (_state.value.mode == Mode.EVENT) {
                val now = SystemClock.elapsedRealtime()
                when (EventEdge.onError(at, edge, EventEdge.malformed(error.errorCode), EventEdge.stuck(error),
                    seeking = pacer.target != null, playOnAgoMs = playOnAt?.let { now - it }, playOnSpot = playOnSpot)) {
                    // D13-6: the old spot's picture met the edge while a seek is pending: the seek's load replaces it.
                    EventEdge.Err.SEEK_GOES_ON -> {
                        Log.i(TAG, "the edge at ${"%.1f".format(at)} while seeking: the seek goes on")
                        return
                    }
                    EventEdge.Err.PLAY_ON -> return playOnAfterStuck(at)
                    EventEdge.Err.STOP -> return stopAtEdge(fromError = true)
                    EventEdge.Err.NOT_EDGE -> Unit
                }
            }
            // Its encoder stopped (day 6): ExoPlayer reports it once what it held has played. Never "Reconnecting…".
            if (header(error, ApiClient.ENDED_HEADER) == "encoder") return encoderEnded(at, rebase = false)
            // Started again after a stop, and the server can't convert that spot at all (422): the copy. Review 3: the
            // restart's 422 normally comes from `/hls` (openSession), caught in encoderEnded and rebaseSession; this
            // is only a load's own 422 reaching ExoPlayer.
            val last = encoderStop
            if (last != null && status(error) == 422 && kotlin.math.abs(at - last) < EncoderStop.AGAIN) return damaged(last, refused = true)
            // Day 12 (D11-10): this device can't decode the picture: the NAS's H.264 conversion, once, not the same bytes.
            if (DecoderRetry.converts(error.errorCode, _state.value.mode, force)) return convertForDevice(at, error.errorCodeName)
            recover(at, "Reconnecting…", error.errorCodeName)
        }
    }

    fun position(): Double = when (_state.value.mode) {
        Mode.EVENT -> eventOffset + player.currentPosition / 1000.0
        else -> player.currentPosition / 1000.0
    }

    private fun duration(): Double {
        val probed = info?.duration ?: 0.0
        val vod = feed?.plan?.duration ?: 0.0
        val native = if (player.duration != C.TIME_UNSET && _state.value.mode != Mode.EVENT) player.duration / 1000.0 else 0.0
        return listOf(vod, probed, native).firstOrNull { it > 0 } ?: 0.0
    }

    private fun refresh() {
        val f = feed
        _state.update {
            it.copy(
                position = pacer.base(position()), // day 12: a grouped seek shows where it goes (D13-5: until it lands)
                duration = duration(),
                playing = player.isPlaying,
                buffering = player.playbackState == Player.STATE_BUFFERING,
                cached = f?.ranges() ?: emptyList(),
                storedFragments = f?.storedCount ?: 0,
                totalFragments = f?.plan?.size ?: 0,
                storageFull = f?.storageFull ?: false,
                atEnd = EndCard.still(it.atEnd, player.playbackState == Player.STATE_ENDED), // day 12: a seek or Replay ends it
            )
        }
    }

    // ----- Starting

    private class Prefetched(val at: Long, val info: PlaybackInfo, val position: com.clearstream.android.api.Position?)
    private val prefetched = HashMap<Long, Prefetched>()

    /**
     * A title page is showing this file: ask for its playback info and saved point now, so Play only has to open
     * the session (the NAS also reads the file's start into memory: `/warm`).
     */
    fun prefetch(mediaId: Long) {
        val cached = prefetched[mediaId]
        if (cached != null && SystemClock.elapsedRealtime() - cached.at < 60_000) return
        scope.launch {
            runCatching {
                val info = scope.async { api.playbackInfo(mediaId, hevcDecoder()) }
                val pos = scope.async { runCatching { points.get(mediaId) }.getOrNull() } // day 13 (D12-10): shared
                prefetched[mediaId] = Prefetched(SystemClock.elapsedRealtime(), info.await(), pos.await()?.also(::learnClock))
            }
        }
    }

    fun play(request: PlayRequest) {
        val handover = _state.value.active // Up next, Play now, another episode picked: a viewing hands over
        stopInternal(save = true)
        if (handover) heldAt = SystemClock.elapsedRealtime() // Day 17: its notification stays until the next source is set
        pressedAt = SystemClock.elapsedRealtime()
        // Only a viewer-initiated open starts a new idle hour.
        if (request.autoplayed == 0) lastInputMs = pressedAt
        unattended = request.autoplayed
        force = false
        decoderRetried = null // day 13
        pacer.reset() // day 12
        recoveries.clear()
        encoderStop = null
        encoderNote = null
        sound = null
        soundNoted = null
        audioNote = null
        damageReported.clear()
        freshStart = true
        loadAt = null // day 9: no load of this viewing yet (Retry)
        renewRefused = false
        blindMedia = null // D11-2: set by start once it knows where it begins
        edge = null // D11-8: set by start from this file's playback-info
        edgeAskingSince = null // D12-11
        edgeUnknown = false // day 22 review A2: set by start, and by each answer after
        openedUnknown = false
        unknownStopAsk?.cancel()
        playOnAt = null // D14-3
        playOnSpot = null // day 14 review
        atEdge = false
        nextAskedAt = SystemClock.elapsedRealtime() // D16-1: start asks for the next episode (findNext)
        // Day 19 / native credits: this viewing's state has no creditsAt yet, and an older viewing's ask can't land in it.
        creditsJob?.cancel()
        creditsJob = null
        creditsViewing++
        creditsDone = false
        creditsAsks = 0
        creditsAskedAt = null
        _state.value = PlayerState(active = true, request = request, loading = true)
        loadJob = scope.launch {
            try {
                start(request, handover)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                Log.w(TAG, "start failed", e)
                _state.update { it.copy(loading = false).failed(e) }
            }
        }
        startTicker()
    }

    /** Stage timings of the current start, logged with the first frame (press-to-picture breakdown). */
    private val stages = StringBuilder()

    private fun mark(stage: String) {
        if (pressedAt > 0) stages.append(" $stage=${SystemClock.elapsedRealtime() - pressedAt}")
    }

    private suspend fun start(request: PlayRequest, handover: Boolean = false) {
        stages.setLength(0)
        hevc = hevcDecoder()
        val id = request.media.id
        val early = prefetched.remove(id)?.takeIf { SystemClock.elapsedRealtime() - it.at < 60_000 }
        // Day 27 review (M1): the prefetch was a look (no `play`). A prefetched "start isn't here" is asked again by the
        // press, with `play`, so the NAS resumes the paused download it belongs to (and the start may be here by now).
        val infoCall = scope.async { PrefetchedInfo.usable(early?.info) ?: api.playbackInfo(id, hevc, play = true) }
        val savedCall = scope.async {
            // D9-3: the clock is learnt as an answer arrives (a prefetched one did then): its server_time ages.
            // D11-2: null here is a failed ask (the server answers a file it has no point for with zeros).
            // D14-1: a prefetched point only while young (OpeningPoint.prefetchUsable); older, asked afresh, beside the
            // subtitles' ask the start waits for anyway.
            val point = early?.takeIf { OpeningPoint.prefetchUsable(SystemClock.elapsedRealtime() - it.at) }?.position
            if (request.startAt != null) null else point ?: runCatching { api.position(id) }.getOrNull()?.also(::learnClock)
        }
        val subtitleCall = scope.async { runCatching { api.subtitles(id) }.getOrDefault(emptyList()) }
        val info = handoverInfo(infoCall, id, handover)
        mark("info")
        this.info = info
        if (info.mode == "unreadable") {
            _state.update { it.copy(loading = false, error = info.reason ?: "This file isn't playable yet.") }
            return
        }
        // D9-3: this device's unsent point when it is newer than the server's (or the server didn't answer). D11-2: the
        // card's or title page's point when the server didn't answer; with none at all the viewing is blind. D11-13: the
        // page's point when it is newer than the answer (a prefetch held through a freeze: [OpeningPoint]).
        val answer = savedCall.await()
        val server = OpeningPoint.server(answer, request.known, clockOffset, nowSec())
        val begin = StartPoint.pick(request.startAt, server, heard = answer != null, local = graph.unsent.get(account(), id),
            known = request.known, offset = clockOffset, nowSec = nowSec())
        blindMedia = id.takeIf { begin.blind }
        // D11-8: a file still downloading starts no closer than 10 s to how far it can be played (the TV app's rule): a
        // session from past there has no playlist to give (503) until more has come.
        edge = info.downloading?.playableSeconds // seekTo's limit too, as before (a file played directly included)
        edgeMotion = info.downloading
        edgeUnknown = info.downloadUnknown
        openedUnknown = info.downloadUnknown && info.downloading == null // review A2: asks again until it knows (unknownTick)
        edgeHeardAt = SystemClock.elapsedRealtime() // D12-11: heard just now
        // D14-2: a point past 95 % of a file still downloading resumes there (EventEdge.resumeAt), not at 0:00.
        val startAt = EventEdge.startAt(EventEdge.resumeAt(begin.at, begin.saved, info.downloading, request.startAt), edge)
        // Day 9 follow-up (U9-4): the language chosen in the last episode when this one has it, else its default track,
        // saying so once it plays.
        val mode = when {
            request.media.kind != "video" || !info.convertible -> Mode.DIRECT
            info.downloading != null -> Mode.EVENT
            else -> Mode.VOD
        }
        // Day 9 review fixes: a file played directly has only its own default track (AudioCarry.start). The want still
        // goes on to the next episode.
        audioWant = request.audio
        val audioStart = AudioCarry.start(info.audio, request.audio, mode == Mode.DIRECT)
        val audio = audioStart.index
        audioNote = audioStart.note
        val subtitles = subtitleCall.await()
        val subtitle = pickSubtitle(subtitles)
        val greedy = mode == Mode.VOD && graph.settings.greedy
        _state.update {
            it.copy(audioTracks = info.audio, audio = audio, subtitleTracks = subtitles, subtitle = subtitle,
                greedy = greedy, mode = mode, duration = info.duration ?: 0.0)
        }
        scope.launch { findNext(request) }
        load(startAt, audio)
    }

    /**
     * D19-3 ([HandoverInfo]): the playback info of [first]; at a hand-over, a busy NAS's 502/503/504 or no answer in
     * time is asked again a few times before the error card (device QA's 503 "qBittorrent request timed out" across a
     * freeze). Anything else, and every viewer's own start, throws as before.
     */
    private suspend fun handoverInfo(first: kotlinx.coroutines.Deferred<PlaybackInfo>, id: Long, handover: Boolean): PlaybackInfo {
        var tries = 0
        while (true) {
            try {
                return if (tries == 0) first.await() else api.playbackInfo(id, hevc, play = true)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                val wait = HandoverInfo.again(e, handover, ++tries) ?: throw e
                Log.i(TAG, "hand-over playback info failed ($e); asking again in $wait ms ($tries/${HandoverInfo.TRIES})")
                delay(wait)
            }
        }
    }

    /** Opens a session at [at] and hands it to the player. Used for start, audio changes and full reloads. */
    private suspend fun load(asked: Double, audio: Int) {
        // Day 12: a grouped seek still waiting (seekLater) is the newest spot asked: any load starts there and the seek
        // has nothing left to send; and a 429's wait (openSession) starts the newest spot asked meanwhile instead.
        var at = pacer.take() ?: asked
        val request = _state.value.request ?: return
        val mode = _state.value.mode
        // Day 13 review: this load is current until a newer one starts or the viewing ends (Back). A session it gets after
        // that is ended, not played (SessionHandover). Day 14: Audio and Subtitles go through loadJob too (replaceLoad);
        // the check stays, since a cancelled load can finish a step before its cancellation lands.
        val mine = ++loads
        val v = viewing
        val current = { loads == mine && viewing == v }
        loadAt = at
        loadPending = true // D17-1: until setSource
        finished = false
        // D13-6: leaving the edge's pause, the film plays (the edge paused it, not the viewer) and the edge's words go.
        if (atEdge) {
            freshStart = EventEdge.leavePlays(fromEdge = true, fresh = freshStart)
            _state.update { it.copy(note = EventEdge.leaveWords(it.note)) }
        }
        atEdge = false // D11-8: a new load leaves the edge (resumeAtEdge, a seek back, Replay)
        stoppedOutside = false // D11-16: a new load is a new source
        // D16b-1: the stop below takes the notification away for a moment; the system UI's late stop for that is stale.
        changedAt = SystemClock.elapsedRealtime()
        changedPresses = presses
        changedFrameAt = null
        heldAt = changedAt // Day 17 (Handover.holdNotification): the notification stays through this stop
        // Stop the old source first: its loads must not reach the server once its feed is gone.
        player.stop()
        endSession()
        eventStart = null
        replacedNote = null
        lastBeat = SystemClock.elapsedRealtime()
        when (mode) {
            Mode.DIRECT -> {
                setSource(api.streamUrl(request.media.id), null, at)
            }
            Mode.EVENT -> {
                val (s, from) = openSession(request.media.id, at, audio, vod = false, current) ?: return
                at = from
                loadAt = from
                session = s
                replacedNote = replacedWords(s)
                s.audio?.let { sound = it }
                eventOffset = s.start
                val url = api.url(s.playlist)
                val local = maxOf(0.0, at - s.start)
                eventStart = EventStart.Target(url, local) // D11-6: ExoPlayer's default position becomes this point
                setSource(url, MimeTypes.APPLICATION_M3U8, local)
            }
            Mode.VOD -> {
                val (s, from) = openSession(request.media.id, at, audio, vod = true, current) ?: return
                at = from
                loadAt = from
                mark("session")
                val url = api.url(s.playlist)
                // Day 13 review: the playlist can wait 90 s ("Getting it ready…"). A Back, Try again or newer load
                // meanwhile, or a playlist that never comes, ends this session here: it isn't `session` yet, so
                // nothing else would (endSession), and it never ends the newer load's.
                val (plan, film) = SessionHandover.prepare(s, current, ::stopLater) {
                    val text = playlistText(url, request.media.id)
                    // Day 25: a session with every soundtrack stores the same fragments whichever one plays.
                    val track = audio.takeUnless { s.audioTracks == AudioSwitch.EVERY }
                    VodPlan.parse(text, url) to filmKey(request.media.id, request.media.mtime, sessionParams(track, hevc, force), text)
                } ?: return
                mark("playlist")
                session = s
                replacedNote = replacedWords(s)
                s.audio?.let { sound = it }
                val next = GreedyFeed(
                    plan, film, request.title + (request.subtitle?.let { " · $it" } ?: ""),
                    if (_state.value.greedy) graph.store else null, api.fetcher, FeedEvents(),
                )
                feed = next
                next.position(at)
                next.start()
                setSource(url, MimeTypes.APPLICATION_M3U8, at)
            }
        }
        pacer.landed() // D13-5: the new source is in place; position() reads it, not the stopped player
    }

    private inner class FeedEvents : GreedyFeed.Listener {
        override fun onChange() {
            if (onChangePosted) return
            onChangePosted = true
            scope.launch {
                delay(400)
                onChangePosted = false
                refresh()
            }
        }

        override fun onDead() {
            scope.launch {
                // Stopped for another screen (day 3): a new session is a fresh start, not a reconnect.
                val f = feed
                when {
                    f?.stoppedBy != null -> restartStopped(position())
                    // Its encoder stopped (day 6): the feed keeps what it holds and the player plays on from it; a new
                    // session (rebase) starts the encoder again at the fragment it never wrote.
                    f?.endedBy != null -> encoderEnded(f.endedAt ?: position(), rebase = true)
                    else -> rebaseSession()
                }
            }
        }
    }

    private fun setSource(url: String, mime: String?, at: Double) {
        val request = _state.value.request ?: return
        val state = _state.value
        val item = MediaItem.Builder()
            .setUri(url)
            .setMediaId(request.media.id.toString())
            .apply { if (mime != null) setMimeType(mime) }
            .setMediaMetadata(
                MediaMetadata.Builder()
                    .setTitle(request.title)
                    .setArtist(request.subtitle)
                    .setDisplayTitle(request.title)
                    .apply { request.artwork?.let { setArtworkUri(Uri.parse(it)) } }
                    .build(),
            )
            // Day 24 P0: every track, so the Subtitles menu only changes the selection (SubtitleSwitch.switch).
            .setSubtitleConfigurations(
                SubtitleSwitch.configurations(state.subtitleTracks, state.subtitle) { t -> Uri.parse(api.subtitleUrl(request.media.id, t.id)) },
            )
            .build()
        // Day 25 (AudioSwitch): the item's soundtrack is flagged in its fragments; the last item's override goes.
        itemAudio = if (everyAudio()) state.audio else 0
        player.trackSelectionParameters = AudioSwitch.parameters(
            SubtitleSwitch.parameters(player.trackSelectionParameters, state.subtitleTracks, state.subtitle, null), state.audio, null)
        player.setMediaItem(item, (at * 1000).toLong())
        player.prepare()
        heldAt = null // Day 17: the new source is in place; its own update shows it
        loadPending = false // D17-1: the player's position is the film's again
        player.playWhenReady = PauseKept.playWhenReady(freshStart, player.playWhenReady) // U6-1: a reload keeps a pause
        freshStart = false
        refresh()
    }

    /**
     * `/hls` with the web player's patience: busy (503) waits as asked, unreachable retries with backoff. Day 12: the
     * start limit's 429 waits Retry-After (1..10 s, StartPacer), saying so, and then asks for the newest spot a seek
     * wanted meanwhile; never the error card. Returns the session and the spot it starts at, or null when a newer
     * seek's own load took over (it starts that spot). Day 13 review: also null once the load is no longer [current] (a
     * newer load started beside it, or Back), and the session it got is ended.
     */
    private suspend fun openSession(mediaId: Long, asked: Double, audio: Int, vod: Boolean, current: () -> Boolean): Pair<HlsSession, Double>? {
        var attempt = 0
        var at = asked
        while (true) {
            try {
                pacer.started()
                // D13-5: a load replaced while this start is on its way ends the session it got (StartPacer.owned).
                val s = StartPacer.owned({ api.hlsSession(mediaId, at, audio, hevc, force, vod) }, ::stopLater)
                return SessionHandover.prepare(s, current, ::stopLater) { s to at }
            } catch (e: ApiException) {
                when (e.status) {
                    429 -> {
                        note(StartPacer.SLOW_DOWN)
                        at = pacer.afterLimit(e.retryAfterSeconds, at) ?: return null
                        continue // not an attempt: the NAS said when
                    }
                    503 -> note("Your library is busy with other films. Starting in a moment…")
                    0 -> note("Reconnecting…")
                    422 -> if (!force) {
                        force = true // the copied video did not work out: convert it
                        continue
                    } else throw e
                    else -> throw screens(e)
                }
                delay(((e.retryAfterSeconds ?: minOf(15.0, 2.0 * (1 shl minOf(attempt, 3))))) .coerceIn(1.0, 15.0).times(1000).toLong())
                attempt++
                if (attempt > 40) throw e
            }
        }
    }

    /** The playlist answers 503 while the server prepares the session; wait up to 90 s. */
    private suspend fun playlistText(url: String, mediaId: Long): String {
        val deadline = SystemClock.elapsedRealtime() + 90_000
        while (true) {
            try {
                return api.text(url)
            } catch (e: ApiException) {
                if (e.status != 503 && e.status != 0) throw e
                if (SystemClock.elapsedRealtime() > deadline) throw ApiException(503, "Your library is busy. Try again in a minute.")
                note("Getting it ready…")
                delay(1000)
            }
        }
    }

    // ----- Recovery

    /**
     * The session ended (server restart, idle reaper after a long pause): open a new one for the same film and
     * hand it to the feed. The player only waits; stored fragments keep playing meanwhile.
     */
    private suspend fun rebaseSession() {
        val request = _state.value.request ?: return
        val old = feed ?: return
        if (recoverJob?.isActive == true) return
        recoverJob = scope.launch {
            var attempt = 0
            val giveUp = SystemClock.elapsedRealtime() + 120_000
            while (isActive && feed === old) {
                var listing = false // the new session's playlist ask, whose 404 is no file gone (EncoderStop.rebase)
                try {
                    val s = try {
                        // Day 13 review: waited for even when this renewal is cancelled (D13-5's StartPacer.owned).
                        StartPacer.owned({ api.hlsSession(request.media.id, position(), _state.value.audio, hevc, force, vod = true) }, ::stopLater)
                    } catch (e: ApiException) {
                        throw screens(e) // the screen limit's card (day 8), through Rebase.CARD
                    }
                    val url = api.url(s.playlist)
                    listing = true
                    // Day 13 review: the new session is this renewal's until the feed has it. Cancelled meanwhile (a
                    // decoder retry's convertForDevice, Back), failed (the next try asks for another), or its feed
                    // replaced by a load that didn't cancel it (Audio, recover): ended here, never set over the newer one.
                    val plan = SessionHandover.prepare(s, { feed === old }, ::stopLater) {
                        VodPlan.parse(playlistText(url, request.media.id), url)
                    } ?: return@launch
                    listing = false
                    if (old.rebase(plan)) {
                        session = s
                        Log.i(TAG, "session rebased to ${s.session}")
                        clearNote()
                    } else {
                        api.stopHls(s.session)
                        load(position(), _state.value.audio) // the plan changed (new file version): start over
                    }
                    return@launch
                } catch (e: Exception) {
                    if (e is kotlinx.coroutines.CancellationException) throw e
                    // Review 3: the new session after an encoder stop (encoderEnded, greedy) refused with 422: no
                    // network problem, so no "Reconnecting…" and no Tailscale: the copy can't be converted from there.
                    val stop = encoderStop
                    val act = if (e is ApiException) EncoderStop.rebase(e.status, stop, listing, e.stopped != null) else EncoderStop.Rebase.RETRY
                    when (act) {
                        EncoderStop.Rebase.DAMAGED -> {
                            damaged(stop!!, refused = true) // endSession's destroy settles the feed's waiters
                            return@launch
                        }
                        // Day 7: the server answered, and its answer won't change by asking again for two minutes (a
                        // 422 with no stop pending, the screen limit…): the plain card at once, in true words.
                        EncoderStop.Rebase.CARD -> {
                            cantRebase(e as ApiException)
                            return@launch
                        }
                        // Day-7 review: the new session was stopped for another screen: no "Reconnecting…", a fresh
                        // start at once, whose answer (the screen limit's card, or the film) is what shows.
                        EncoderStop.Rebase.STOPPED -> {
                            restartStopped(position())
                            return@launch
                        }
                        EncoderStop.Rebase.RETRY -> Unit
                    }
                    note("Reconnecting…")
                    if (SystemClock.elapsedRealtime() > giveUp) {
                        old.failWaiters(FeedException("Can't reach your Static server"))
                        _state.update { it.copy(error = "Can't reach your Static server. Check Tailscale, then try again.") }
                        return@launch
                    }
                    delay(minOf(15_000L, 1000L shl minOf(attempt++, 4)))
                }
            }
        }
    }

    /**
     * The greedy feed's new session was refused by a server that answered ([EncoderStop.Rebase.CARD]). The feed can
     * fetch nothing more, so the film stops (a card over a picture that still moves would be untrue) with "Can't
     * play this right now", Try again (a full load: for a 422, openSession then asks for the forced conversion, unless
     * this film is already forced) and Back.
     */
    private fun cantRebase(e: ApiException) {
        val at = position()
        Log.i(TAG, "session renewal refused (${e.status}) at ${"%.1f".format(at)}")
        loadJob?.cancel()
        player.stop()
        endSession()
        // Day-8 review: the renewal asked at [at], not at the viewing's first load (loadAt): the card's take-back starts here.
        _state.update { if (e.status == 422) it.copy(loading = false, note = null, error = EncoderStop.cantPlayFrom(at)) else it.copy(loading = false, note = null).failed(e, at) }
    }

    /**
     * Another screen took this session's place (PT-3, day 3: `X-Clearstream-Stopped` on its 404). Not a network
     * problem, so no "Reconnecting…" and no backoff: start again at once, and the start's answer is what shows: the
     * server's reason (409, "Your account is already playing on 2 other screens… Playback here stopped when one of
     * them started…") as the error, or the film again when the account has room by then.
     */
    private fun restartStopped(at: Double) {
        if (_state.value.request == null) return
        Log.i(TAG, "session ${session?.session} was stopped for another screen")
        session = null // already gone on the server: no DELETE for it
        recoverJob?.cancel()
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(at, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(loading = false, note = null).failed(e) }
            }
        }
    }

    /** The `X-Clearstream-Stopped` reason of the 404 behind a player error (ExoPlayer's own HLS loads), or null. */
    private fun stoppedBy(error: PlaybackException): String? = header(error, ApiClient.STOPPED_HEADER)

    /** A header of the 404 behind a player error (ExoPlayer's own HLS loads), or null. */
    private fun header(error: PlaybackException, name: String): String? {
        var cause: Throwable? = error.cause
        while (cause != null) {
            if (cause is HttpDataSource.InvalidResponseCodeException) {
                if (cause.responseCode != 404) return null
                return cause.headerFields.entries
                    .firstOrNull { it.key.equals(name, ignoreCase = true) }?.value?.firstOrNull()
                    ?.takeIf { it.isNotBlank() }
            }
            cause = cause.cause
        }
        return null
    }

    /** The HTTP status behind a player error: ExoPlayer's own loads or the greedy feed's, else 0. */
    private fun status(error: PlaybackException): Int {
        var cause: Throwable? = error.cause
        while (cause != null) {
            if (cause is HttpDataSource.InvalidResponseCodeException) return cause.responseCode
            if (cause is FeedException) return cause.status
            cause = cause.cause
        }
        return 0
    }

    /**
     * Its encoder stopped after writing part of the film (day 6, [EncoderStop]): [stop] is where. [rebase]: the
     * greedy feed holds what came and keeps playing it, so only the session is renewed; otherwise ExoPlayer has
     * played what it held, and the film starts again where it is, in the same mode. A file still downloading only
     * starts again (with backoff, as a reconnect, but with these words).
     */
    private fun encoderEnded(stop: Double, rebase: Boolean, asked: Boolean = false) {
        if (_state.value.request == null) return
        // Day 22 review A2: not known yet: ask the NAS once before deciding (a damaged film gets its card once it
        // knows; a download, its restart). Still unknown after that ask: a download's restart, as below.
        if (edgeUnknown && !asked) {
            if (unknownStopAsk?.isActive == true) return
            val id = _state.value.request?.media?.id
            unknownStopAsk = scope.launch {
                refreshEdge()
                if (_state.value.request?.media?.id == id) encoderEnded(stop, rebase, asked = true)
            }
            return
        }
        val at = position()
        // Day 22: or the NAS couldn't ask its download client (download_unknown): not known is not finished, so never
        // "damaged" for it; it starts again, as a download does. Review A2: or a download heard of after such a start.
        val downloading = EventEdge.stopIsDownload(_state.value.mode == Mode.EVENT, edgeUnknown, openedUnknown, edge)
        when (EncoderStop.decide(stop, at, if (downloading) null else encoderStop, duration())) {
            EncoderStop.Act.NONE -> return
            EncoderStop.Act.DAMAGED -> return damaged(stop)
            EncoderStop.Act.RESTART -> Unit
        }
        Log.i(TAG, "session ${session?.session}: its encoder stopped at ${"%.1f".format(stop)}; starting it again")
        val words = EncoderStop.words(stop)
        if (downloading) return recover(at, words, "encoder")
        encoderStop = stop
        note(words)
        if (rebase) {
            scope.launch { rebaseSession() } // clears the words once the new session is in place
            return
        }
        encoderNote = words
        recoverJob?.cancel()
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(at, _state.value.audio) // its DELETE frees the place: the server still lists the session
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                // Review 3: `/hls` can't convert from the stop (422, forced already): the copy, in its own words.
                if (e is ApiException && EncoderStop.refused(e.status, encoderStop)) return@launch damaged(stop, refused = true)
                _state.update { it.copy(loading = false, note = null).failed(e) }
            }
        }
    }

    /**
     * Twice near [spot], or [refused]: started again there, the NAS can't convert it (review 3): the copy is damaged
     * there. The film stops with the words and a way past it (or Back).
     */
    private fun damaged(spot: Double, refused: Boolean = false) {
        Log.i(TAG, "its encoder stopped ${if (refused) "and the restart was refused" else "twice"} near ${"%.1f".format(spot)}: damaged")
        encoderStop = null
        encoderNote = null
        recoverJob?.cancel()
        loadJob?.cancel()
        player.stop()
        endSession()
        _state.update { it.copy(loading = false, note = null, error = if (refused) EncoderStop.refusedDetail(spot) else EncoderStop.damagedDetail(spot), damagedAt = spot) }
        reportDamaged(spot, refused)
    }

    /** Day 7: the card's spot goes to library health, once a viewing for each spot (the web player's reportDamaged). */
    private fun reportDamaged(spot: Double, refused: Boolean) {
        val id = _state.value.request?.media?.id ?: return
        val report = EncoderStop.report(spot, refused, info?.mode ?: "", _state.value.greedy, agent())
        if (!damageReported.add(report.damagedAt)) return
        scope.launch(NonCancellable + Dispatchers.IO) { api.reportDamaged(id, report) }
    }

    private fun agent() = "Clearstream Android ${BuildConfig.VERSION_NAME} (${Build.MANUFACTURER} ${Build.MODEL}) Android ${Build.VERSION.RELEASE}"

    /**
     * Day 8: the first picture of a viewing goes to the server's diagnostics (event "start"), as the web player, the
     * TV and the Roku send it: Android sent none, so its starts weren't counted.
     */
    private fun reportStart() {
        val id = _state.value.request?.media?.id ?: return
        // Day 13 (D12-13): the mode that plays (Starts.mode: `force` is a conversion), and the decoder retry.
        val retried = decoderRetried
        decoderRetried = null
        val report = Starts.report(Starts.mode(info?.mode ?: "", force), _state.value.greedy, feed?.storedCount, position(),
            info?.audio?.size ?: 0, agent(), retried)
        scope.launch(Dispatchers.IO) { api.reportStart(id, report) }
    }

    /**
     * Day 8: the screen limit's 409 ([ScreensCard.asks]) with the server's words for which screen took this one's
     * place, marked for "Play here instead"; else [e] as it was (an older server, none recorded, a failed ask).
     */
    private suspend fun screens(e: ApiException): ApiException {
        if (!ScreensCard.asks(e.status, e.message)) return e
        val taken = takenWords() ?: return e
        return ApiException(409, taken, takeBack = true)
    }

    /**
     * Day 14: [s]'s `replaced` words (a start or a quiet renewal stopped another screen) with the stopped screen's time
     * as a clock time when the answer came ([Heartbeat.renewalNote]), so the note shown at its picture isn't stale.
     */
    private fun replacedWords(s: HlsSession): String? =
        Heartbeat.renewalNote(s, System.currentTimeMillis(), android.text.format.DateFormat.is24HourFormat(context))

    /** The card's words from `/api/media/screens/taken`, or null (none, or no answer). */
    private suspend fun takenWords(): String? =
        // Day 12: "since 03:10" on this device's clock (ScreensCard.words), never the server's "1 s ago" gone stale.
        api.screenTaken()?.let {
            ScreensCard.words(it, System.currentTimeMillis(), android.text.format.DateFormat.is24HourFormat(context))
        }?.takeIf { it.isNotBlank() }

    /**
     * Day 8: "Play here instead" on the screen limit's card ([ScreensCard]). One press, one ask (the button waits for
     * it). The start goes ahead only while this viewing is still the one open and the card still shows (Back, or
     * another film, while the NAS answered: nothing reopens); it plays, as Try again does. A failure says why on the
     * card and the button works again.
     */
    fun takeBack() {
        val state = _state.value
        if (state.request == null || !ScreensCard.shows(state) || state.takingBack) return
        val mine = viewing
        val at = state.takeBackAt
        _state.update { it.copy(takingBack = true, said = null) }
        scope.launch {
            val words = try {
                api.takeBack()
                null
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                ScreensCard.failed((e as? ApiException)?.status ?: 0, e.message)
            }
            if (viewing != mine || !ScreensCard.shows(_state.value)) return@launch
            if (words != null) {
                _state.update { it.copy(takingBack = false, said = words) }
                return@launch
            }
            Log.i(TAG, "took this screen's place back at ${"%.1f".format(at)}")
            _state.update { it.copy(error = null, takeBack = null, takingBack = false, said = null, loading = true) }
            recoveries.clear()
            freshStart = true // "Play here": it plays
            recoverJob?.cancel()
            loadJob?.cancel()
            loadJob = scope.launch {
                try {
                    load(at, _state.value.audio)
                } catch (e: Exception) {
                    if (e is kotlinx.coroutines.CancellationException) throw e
                    _state.update { it.copy(loading = false, note = null).failed(e) }
                }
            }
        }
    }

    /**
     * An error card for [e] in plain words; the screen limit's ([ApiException.takeBack]) offers "Play here instead",
     * which starts at [at]: where the refused ask wanted to start (a load's own point, or the renewal's, cantRebase).
     */
    private fun PlayerState.failed(e: Throwable, at: Double? = loadAt): PlayerState =
        Retry.mark(ScreensCard.card(this, friendly(e), (e as? ApiException)?.takeBack == true, at ?: 0.0), at) // day 9: Try again's point too

    /** The damage card's way out: a minute past the spot. */
    fun skipDamage() {
        val spot = _state.value.damagedAt ?: return
        val to = EncoderStop.skipTo(spot, duration()) ?: return
        recoveries.clear()
        freshStart = true // the viewer chose to go on
        _state.update { it.copy(error = null, damagedAt = null, loading = true) }
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(to, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(loading = false).failed(e) }
            }
        }
    }

    /** Where the damage card's skip would go, or null (the film's last seconds): the card then offers Back only. */
    fun damageSkipTarget(): Double? = _state.value.damagedAt?.let { EncoderStop.skipTo(it, duration()) }

    /**
     * The conversion couldn't read the sound (day 6: the `/hls` answer's `audio`, or `/stats`' for native VOD): said
     * over the picture once a viewing for each, after another screen's note has had its time.
     */
    private fun soundDue() {
        audioDue()
        val value = sound ?: return
        if (value == soundNoted || !player.isPlaying || _state.value.notice != null) return
        val text = soundNote(value) ?: return
        soundNoted = value
        showNotice(text, SOUND_MS)
    }

    /**
     * The playing heartbeat (day 3): every [BEAT_MS] while the picture moves (not paused, not buffering), so the
     * server counts this screen as watching when its fragments come from storage. Its answer also says when another
     * screen took the session, which a player playing from storage would otherwise only notice much later.
     */
    private fun beat() {
        val s = session ?: return
        val now = SystemClock.elapsedRealtime()
        if (!player.isPlaying || beating || now - lastBeat < BEAT_MS) return
        lastBeat = now
        beating = true
        scope.launch {
            val answer = try { api.sessionBeat(s.session, playing = true) } finally { beating = false }
            if (session !== s) return@launch
            if (answer.stopped != null) return@launch restartStopped(position())
            // D9-2: the server no longer has the session (a restart). A film whose fragments all come from storage never
            // asks the server for one, so nothing renewed it and the server stopped counting this screen.
            if (Heartbeat.renews(answer, _state.value.mode, feed != null, renewRefused)) renewQuietly(s)
            // Day 6. Its encoder's stop (`answer.ended`) is left to the loads: the feed meets it at the fragment it
            // never wrote, ExoPlayer once what it held has played, and a feed holding the whole film doesn't need it.
            answer.audio?.let { sound = it; soundDue() }
        }
    }

    /**
     * D9-2 (docs/PLAY-NOW.md "Day 9: Android fixes"): a new session at the current point for the [gone] one, handed to
     * the feed, quietly: no words, no spinner, no card, and the picture plays on from storage whatever happens. One ask
     * a heartbeat while the server is busy or away; a refusal (the screen limit, a changed file) stops asking for this
     * viewing, and the film plays on from storage as before.
     */
    private fun renewQuietly(gone: HlsSession) {
        val request = _state.value.request ?: return
        val old = feed ?: return
        if (renewing || recoverJob?.isActive == true) return
        renewing = true
        scope.launch {
            var opened: HlsSession? = null
            try {
                val s = api.hlsSession(request.media.id, position(), _state.value.audio, hevc, force, vod = true)
                opened = s
                val url = api.url(s.playlist)
                var text: String? = null
                for (attempt in 0 until 10) { // the playlist answers 503 while the server prepares it
                    text = try { api.text(url) } catch (e: ApiException) { if (e.status != 503) throw e; null }
                    if (text != null) break
                    delay(1000)
                }
                if (session !== gone || feed !== old || text == null) return@launch
                if (old.rebase(VodPlan.parse(text, url))) {
                    session = s
                    opened = null
                    Log.i(TAG, "session ${gone.session} was gone; renewed quietly as ${s.session}")
                    // D10-4: quiet, unless the new session stopped another screen of the account (a phone paused past
                    // the NAS's 75 s park, two other screens started meanwhile, then Play): the server's words say so.
                    replacedWords(s)?.let { showNotice(it) }
                } else {
                    renewRefused = true // a new file version: its own load would restart the picture
                }
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                if (e !is ApiException || !Heartbeat.askAgain(e.status)) renewRefused = true
                Log.i(TAG, "quiet renewal of ${gone.session} failed (${(e as? ApiException)?.status ?: e.javaClass.simpleName})")
            } finally {
                renewing = false
                opened?.let { s -> scope.launch(NonCancellable + Dispatchers.IO) { api.stopHls(s.session) } }
            }
        }
    }

    /** Day 9 follow-up: the next episode has no track in the chosen language ([AudioCarry.missing]), once it plays. */
    private fun audioDue() {
        val text = audioNote ?: return
        if (!player.isPlaying || _state.value.notice != null) return
        audioNote = null
        showNotice(text, SOUND_MS)
    }

    private fun showNotice(text: String, ms: Long = NOTICE_MS) {
        noticeJob?.cancel()
        _state.update { it.copy(notice = text) }
        noticeJob = scope.launch {
            delay(ms)
            _state.update { if (it.notice == text) it.copy(notice = null) else it }
            soundDue() // a sound note waits for another screen's note
        }
    }

    /** A player error: start again at the same point, same mode, with backoff; give up after 6 in 2 minutes. */
    private fun recover(at: Double, text: String, reason: String) {
        val now = SystemClock.elapsedRealtime()
        recoveries.removeAll { now - it > 120_000 }
        recoveries += now
        if (recoveries.size > 6) {
            _state.update { it.copy(error = "Playback keeps failing ($reason). Try again, or play it in the web app.") }
            return
        }
        note(text)
        val wait = minOf(15_000L, 1000L shl maxOf(0, recoveries.size - 2))
        // D14-3: a seek pending is where the viewer is going: the reconnect starts there, never at the spot it replaces
        // (the seek's load it cancels here had taken that spot from the pacer already).
        val spot = pacer.target ?: at
        loadJob?.cancel()
        loadJob = scope.launch {
            delay(wait)
            try {
                load(spot, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.failed(e) }
            }
        }
    }

    /**
     * Day 12 (D11-10, [DecoderRetry]): a new session at [at] with `force=true`, the NAS's conversion to H.264, for the
     * rest of this viewing (seeks, Audio and reloads keep it; play() clears it). The words go with its first picture.
     */
    private fun convertForDevice(at: Double, code: String) {
        if (_state.value.request == null) return
        Log.i(TAG, "this device couldn't decode ${_state.value.request?.media?.id} at ${"%.1f".format(at)} ($code): asking for the conversion")
        force = true
        decoderRetried = code // day 13 (D12-13): said in the conversion's start report (reportStart)
        encoderNote = DecoderRetry.WORDS // cleared as its encoder's words are, when the picture plays
        note(DecoderRetry.WORDS)
        recoverJob?.cancel()
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(at, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(loading = false, note = null).failed(e) }
            }
        }
    }

    fun retry() {
        val state = _state.value
        val request = state.request ?: return
        // Day 9: the failed load's point while its card shows (a refused first start resumed at 1:10:00 restarted at
        // 0:00 here, since position() is 0 before any picture). Null: the saved point, as the first press.
        val at = Retry.at(state, position())
        _state.update { it.copy(error = null) }
        recoveries.clear()
        freshStart = true // "Try again": the viewer chose to go on
        if (info == null) play(request.copy(startAt = at)) else recover(at ?: loadAt ?: 0.0, "Starting again…", "retry")
    }

    // ----- Controls

    fun togglePlay() {
        touch()
        cancelNext() // D19-2: the viewer acted (Watch again on the end card, or Play/Pause): no hand-over behind it
        playOnJob?.cancel() // D19-7: a second press wins over a Play still asking the server's point
        if (atEdge) return resumeAtEdge() // D11-8: goes on only once the download has gone further
        // Day 11 (Replay): at the end, Play replays from the film's 0:00 and plays. The flip alone paused it there.
        // Day 11 review (D11-16): after a stop from outside the app, a new load from where it stopped.
        val press = Replay.press(player.playbackState == Player.STATE_ENDED, player.playWhenReady, idleAfterOutsideStop())
        if (press.again) playAgain()
        if (press.fromStart) replayFromStart()
        // Stopped by a pause (the viewer's, the TV leaving), not a wait; a load on its way asked the server's point itself.
        val paused = pausedAt?.takeIf { !player.playWhenReady && !_state.value.loading }
        if (press.play && !press.again && !press.fromStart && paused != null &&
            SystemClock.elapsedRealtime() - paused >= PlayOn.ASK_AFTER_MS) return playOnAfterPause()
        player.playWhenReady = press.play
        refresh()
    }

    /**
     * D19-7 ([PlayOn]): Play after a pause of [PlayOn.ASK_AFTER_MS] or more asks the server's point first; when another
     * screen saved one since the pause, the film goes on from there, so this device's saves don't pull the server's
     * point back. No answer within [PlayOn.ASK_MS]: on from here, as before. Nothing is saved meanwhile (paused).
     */
    private fun playOnAfterPause() {
        val id = _state.value.request?.media?.id ?: return run { player.playWhenReady = true; refresh() }
        val here = position()
        val total = duration()
        val v = viewing
        playOnJob = scope.launch {
            val server = kotlinx.coroutines.withTimeoutOrNull(PlayOn.ASK_MS) {
                runCatching { api.position(id) }.getOrNull()?.also(::learnClock)
            }
            if (viewing != v || _state.value.request?.media?.id != id) return@launch
            PlayOn.from(server, pausedSec, clockOffset, here, total)?.let { to ->
                Log.i(TAG, "play after a pause: the server's point ${"%.1f".format(to)} is newer than the pause at ${"%.1f".format(here)}")
                seekTo(to)
            }
            player.playWhenReady = true
            refresh()
        }
    }

    /** D11-16: the player was stopped from outside the app (SessionPlayer.stop) and is still idle. */
    private fun idleAfterOutsideStop(): Boolean = stoppedOutside && player.playbackState == Player.STATE_IDLE

    /**
     * D11-16: the media session stopped the player from outside the app (SessionPlayer.stop: on the phone, Android's
     * system UI, 1.2 s after the first frame). The app's own stop (stopInternal) and its loads stop the ExoPlayer
     * itself, not through the session, so they don't come here. The words say what happened; Play starts again. At the
     * download edge Play keeps the edge's rule: left as it is.
     *
     * Day 17 (D17-1, [Handover.outsideStop]): a load on its way (a slow start, Up next's next episode, a reconnect) was
     * left as well, and it then played the film: the Stop was lost. Now it is cancelled, with any session renewal, and
     * the player stays stopped with the same words; Play starts that load again ([playAgain]).
     */
    fun sessionStopped() {
        val onItsWay = loadJob?.isActive == true || recoverJob?.isActive == true
        val act = Handover.outsideStop(_state.value.active, player.playbackState == Player.STATE_IDLE, atEdge, onItsWay)
        if (act == Handover.OutsideStop.NONE) return
        if (act == Handover.OutsideStop.CANCEL_LOAD) {
            loadJob?.cancel()
            recoverJob?.cancel()
            pressedAt = 0 // a start stopped before its picture has no first_frame time
            heldAt = null // a real stop: its notification goes (Handover.holdNotification)
            Log.i(TAG, "stopped from outside the app while loading ${loadAt?.let { "%.1f".format(it) } ?: "the start"}")
        } else {
            Log.i(TAG, "stopped from outside the app at ${"%.1f".format(position())}")
        }
        stoppedOutside = true
        _state.update { it.copy(loading = false, note = OUTSIDE_STOP) }
        refresh()
    }

    /**
     * Day 16 (D16b-1, [Handover]): is the session's stop the system UI's late answer to this load's own hand-over? Then
     * [SessionPlayer.stop] ignores it and the new item plays on. Past [Handover.ECHO_MS] from the load's own stop and
     * [Handover.QUIET_MS] from its first frame, after any press, or after one stop ignored, a stop is a real one
     * (sessionStopped).
     */
    fun sessionStopIsStale(): Boolean {
        val now = SystemClock.elapsedRealtime()
        val stale = _state.value.active &&
            Handover.staleStop(changedAt, changedFrameAt, presses != changedPresses, now)
        if (stale) {
            Log.i(TAG, "ignored a stop from outside the app ${changedFrameAt?.let { now - it } ?: -1} ms after the first frame")
            changedAt = null // Day 16 review: one per hand-over (the system UI's one late stop); a second Stop is real
        }
        return stale
    }

    /**
     * Day 17 ([Handover.holdNotification]): should PlaybackService keep the notification instead of an update that would
     * take it away ([showsNothing])? The ms until it asks again, or null: update now.
     *
     * Day 17 review ([Handover.holdRanOut]): when the hold runs out with the source still on its way, this update takes
     * the notification away; that removal is the hand-over's stop now, so the system UI's late answer to it is stale and
     * the next episode still plays. Once: the hold ends here.
     */
    fun notificationHold(showsNothing: Boolean): Long? {
        val now = SystemClock.elapsedRealtime()
        if (Handover.holdRanOut(heldAt, now, showsNothing)) {
            heldAt = null
            changedAt = now
            changedPresses = presses
            Log.i(TAG, "notification hold ran out before the next source: its removal's late stop is stale")
            return null
        }
        return Handover.holdNotification(heldAt, now, showsNothing)
    }

    /**
     * Day 17 (D17-1): a pause while a load is on its way (the session's Pause, also when the player was already paused
     * before this viewing; a call or headphones out: Handover.systemPause) is kept. The load's setSource played a new viewing whatever the
     * player had (PauseKept: freshStart), so the film started anyway once the NAS answered.
     */
    fun pausedWhileLoading() {
        if (loadJob?.isActive != true || !freshStart) return
        freshStart = false
        Log.i(TAG, "paused while loading: it stays paused once its source is set")
    }

    /** D11-16: the session's Play after an outside stop ([SessionPlayer.prepare]): the app's own way (true). */
    fun sessionPlayAfterStop(): Boolean {
        if (!idleAfterOutsideStop()) return false
        touch()
        playAgain()
        return true
    }

    /** D11-16: a new load from where the outside stop left the player, playing, saying so until its picture. */
    private fun playAgain() {
        stoppedOutside = false
        // D17-1 (Handover.againAt): a stop that cancelled a load goes on from that load's spot; one before this viewing's
        // first load (its playback info still on its way) starts the viewing again, from its own point.
        val request = _state.value.request
        val at = Handover.againAt(loadAt, loadPending, position())
        if (at == null) {
            Log.i(TAG, "playing again after an outside stop before the start's load")
            if (request != null) play(request.copy(autoplayed = 0)) // the viewer's Play
            return
        }
        Log.i(TAG, "playing again after an outside stop from ${"%.1f".format(at)}")
        note("Starting again…")
        freshStart = true // the viewer's Play
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(at, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(loading = false, note = null).failed(e) }
            }
        }
    }

    /**
     * Day 11: the film's 0:00. On an event load whose 0:00 isn't the film's, a new load at 0:00, with no save until it
     * is in place: position() reads the old load's offset meanwhile, and a save then would write where that load
     * began as the place to resume (the web player's `positionReady`). Elsewhere a seek, as before.
     */
    private fun replayFromStart() {
        finished = false
        if (_state.value.mode != Mode.EVENT || eventOffset <= 0) return seekTo(0.0)
        touch()
        replaying = true
        scope.launch {
            try {
                runCatching { load(0.0, _state.value.audio) }.onFailure { e ->
                    if (e is kotlinx.coroutines.CancellationException) throw e
                    _state.update { it.failed(e) }
                }
            } finally {
                replaying = false
            }
        }
    }

    /**
     * D11-7b: the media session's Play with the player at its end ([SessionPlayer]: media3 seeks to the default
     * position first, which on an event load is 6 s from its newest fragment). A real end of this load replays from the
     * film's 0:00, as the app's own Play does (true: the session's seek is skipped, and its play() plays the replay).
     * An early end (the stream stopped short) is left to the session, as before.
     */
    fun sessionPlayAtEnd(): Boolean {
        if (player.playbackState != Player.STATE_ENDED || !finished) return false
        touch()
        replayFromStart()
        return true
    }

    // ----- The download edge (D11-8, EventEdge)

    /**
     * Playing a file still downloading: ask how far it has got when near there, and pause at it. Day 12 (D12-11): only at
     * a fresh figure of it (EventEdge.step); one asked up to 10 s before paused the film 8 s short of the download.
     */
    private fun edgeTick(at: Double) {
        if (atEdge) return
        val now = SystemClock.elapsedRealtime()
        when (EventEdge.step(at, edge, now - edgeHeardAt, edgeAskingSince?.let { now - it }, seeking = pacer.target != null)) {
            EventEdge.Step.ASK -> scope.launch { refreshEdge() }
            EventEdge.Step.STOP -> stopAtEdge(fromError = false)
            EventEdge.Step.PLAY -> Unit
        }
    }

    /** D12-12: waiting at the edge (the ticker, every ASK_EVERY_MS): the words follow the download, and it goes on. */
    private fun edgeWaitTick() {
        if (pacer.target != null) return // D13-6: a seek's own load leaves the edge
        val now = SystemClock.elapsedRealtime()
        if (EventEdge.waitAsk(now - edgeHeardAt, edgeAskingSince?.let { now - it })) scope.launch { askAtEdge(viewer = false) }
    }

    /**
     * Day 22 review A2: while the NAS can't say (`download_unknown`), ask it again every ASK_EVERY_MS, as the web's 10 s
     * refresh, until an answer knows: a download then gets its edge (EventEdge.holds), a finished film stops asking.
     * Out of sight it asks nothing, as the web's hidden page. The ask is marked at once, so edgeTick doesn't ask too.
     */
    private fun unknownTick() {
        if (away) return
        val now = SystemClock.elapsedRealtime()
        if (!EventEdge.unknownAsk(edgeUnknown, now - edgeHeardAt, edgeAskingSince?.let { now - it })) return
        edgeAskingSince = now
        scope.launch { refreshEdge() }
    }

    /** How far the file can be played now, from a fresh playback-info (none once it is downloaded). */
    private suspend fun refreshEdge() {
        val id = _state.value.request?.media?.id ?: return
        edgeAskingSince = SystemClock.elapsedRealtime()
        try {
            val fresh = api.playbackInfo(id, hevc)
            if (_state.value.request?.media?.id == id) {
                edge = EventEdge.next(edge, fresh.downloading, fresh.downloadUnknown)
                edgeUnknown = fresh.downloadUnknown
                if (!fresh.downloadUnknown) edgeMotion = fresh.downloading // day 22: no speed said from an old answer
            }
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            // unanswered: the edge heard last stands (D12-11: and counts as heard, so the film pauses at it)
        } finally {
            edgeAskingSince = null
            edgeHeardAt = SystemClock.elapsedRealtime()
        }
    }

    /**
     * Waiting at the edge: ask how far the download has got, then go on from here (the [viewer]'s Play, or by itself
     * with the app in front: EventEdge.goesOn), else say how far it reaches now (D12-12: never a stale "up to").
     */
    private suspend fun askAtEdge(viewer: Boolean) {
        val at = position()
        refreshEdge()
        if (!atEdge || pacer.target != null) return // D13-6: a seek pending leaves the edge with its own load
        if (if (viewer) EventEdge.canGoOn(at, edge) else EventEdge.goesOn(at, edge, away)) return goOnFromEdge(at)
        _state.update { it.copy(loading = false) }
        note(edge?.let { EventEdge.waitWords(it, edgeMotion, edgeUnknown) } ?: PauseKept.words(position()))
    }

    /**
     * At the edge: paused, with the TV app's words, and no restart. After a load error there ([fromError]) the player
     * has stopped and its session can give nothing more: it is ended, and Play opens a new one once there is more.
     */
    private fun stopAtEdge(fromError: Boolean) {
        val first = !atEdge
        atEdge = true
        loadJob?.cancel()
        recoverJob?.cancel()
        player.playWhenReady = false
        if (fromError) {
            player.stop()
            endSession()
        }
        edge?.let { note(EventEdge.waitWords(it, edgeMotion, edgeUnknown)) } // D12-12: and that it goes on by itself
        _state.update { it.copy(loading = false) } // a first start that met the edge: no spinner under the words
        Log.i(TAG, "at the download edge ${edge?.let { "%.1f".format(it) }} (${if (fromError) "load error" else "playing"})")
        // The words say how far it reaches now. D12-11: a pause while playing came at a figure just heard (no ask).
        if (first && fromError) scope.launch { askAtEdge(viewer = false) }
        refresh()
    }

    /**
     * Day 14 (D14-3, EventEdge.onError's PLAY_ON): the event playlist stopped growing (the download's edge) while the
     * picture is short of it, e.g. just after a Back 10 press there. The session still holds everything up to the edge:
     * the player is prepared again on it at this spot, with no new session and no "Reconnecting…", and the ticker's
     * pause at the edge (EventEdge.step) comes as usual. The start line follows the spot, so a default position is it.
     */
    private fun playOnAfterStuck(at: Double) {
        playOnAt = SystemClock.elapsedRealtime()
        playOnSpot = at // day 14 review: a repeat with the picture still here is the edge (EventEdge.onError)
        Log.i(TAG, "the playlist stopped growing at ${"%.1f".format(at)} (edge ${edge?.let { "%.1f".format(it) }}): the same session goes on")
        val local = maxOf(0.0, at - eventOffset)
        eventStart = eventStart?.copy(startSec = local)
        player.seekTo((local * 1000).toLong())
        player.prepare()
        if (edgeAskingSince == null) scope.launch { refreshEdge() } // how far the download reaches now, for the ticker's pause
        refresh()
    }

    /** Play at the edge: once the download has gone 10 s further (or is done), a new load from here, playing. */
    private fun resumeAtEdge() {
        scope.launch { askAtEdge(viewer = true) }
    }

    /** D11-8 / D12-12: the download went 10 s past [at] (or is done): a new load from there, playing. */
    private fun goOnFromEdge(at: Double) {
        Log.i(TAG, "the download went on to ${edge?.let { "%.1f".format(it) } ?: "the end"}: playing from ${"%.1f".format(at)}")
        clearNote()
        freshStart = true // the viewer's Play, or the edge's own going on (D12-12): it plays
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(at, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.copy(loading = false, note = null).failed(e) }
            }
        }
    }

    // Day 12: presses add up while grouped. D13-5: until the seek lands, not from the stopped player (StartPacer.base).
    fun seekBy(seconds: Double) = seekTo(seekBase() + seconds)

    /** D13-5: where a press counts from: the pending seek's target, else the picture's position (the scrubber's base). */
    fun seekBase(): Double = pacer.base(position())

    /** D13-6: a seek within the buffer from the edge's pause: it plays there, and the edge's words go. */
    private fun leaveEdgeHere() {
        if (!atEdge) return
        atEdge = false
        player.playWhenReady = EventEdge.leavePlays(fromEdge = true, fresh = false)
        _state.update { it.copy(note = EventEdge.leaveWords(it.note)) }
    }

    /**
     * Day 12 (StartPacer): an event seek outside the buffer. The newest target replaces any not yet sent and goes once
     * the presses have stopped for 700 ms, 2 s after the last start, and after a 429's Retry-After. It replaces the
     * load on its way (loadJob), as Try again does; it used to be one more `/hls` start per press, in parallel.
     */
    private fun seekLater(t: Double) {
        pacer.ask(t)
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                val at = pacer.next() ?: return@launch
                load(at, _state.value.audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                pacer.landed() // D13-5: a failed seek is pending no more
                _state.update { it.copy(loading = false).failed(e) }
            }
        }
    }

    fun seekTo(target: Double) {
        touch()
        val end = duration()
        val limit = edge?.let { it - EventEdge.START_BEFORE } ?: Double.MAX_VALUE // D11-8: the latest edge heard
        val t = target.coerceIn(0.0, if (end > 0) maxOf(0.0, end - 1) else target).coerceAtMost(maxOf(0.0, limit))
        seekStartedAt = SystemClock.elapsedRealtime()
        when (_state.value.mode) {
            Mode.EVENT -> {
                // An event session only holds what it produced: outside the buffer, reload at the target. Day 12:
                // grouped (seekLater), so a held arrow or fast presses are a handful of starts, not one each.
                // D13-5: not while a seek is pending, a start on its way included: the stopped player's buffer is the old spot's.
                // D14-5: a press that doesn't move the pending target (held at 0:00, say) starts nothing.
                // D14-3: nor does a dead player's buffer take a press while a reconnect waits: it goes as its own seek.
                val local = t - eventOffset
                pacer.pressed() // D15-1: in the buffer or not, part of the burst
                if (!pacer.moves(t)) {
                    Log.i(TAG, "a seek to ${"%.1f".format(t)}, already the pending target: nothing new to start")
                } else if (StartPacer.inBuffer(local, player.bufferedPosition, pending = pacer.target != null,
                        idle = player.playbackState == Player.STATE_IDLE)) {
                    player.seekTo((local * 1000).toLong())
                    leaveEdgeHere() // D13-6
                } else seekLater(t)
            }
            else -> {
                val f = feed
                seekStored = f?.plan?.indexAt(t)?.let { it in f.storedIndices() } ?: false
                f?.position(t)
                player.seekTo((t * 1000).toLong())
            }
        }
        refresh()
    }

    fun setSpeed(speed: Float) {
        player.setPlaybackSpeed(speed)
        _state.update { it.copy(speed = speed) }
    }

    fun setAudio(index: Int) {
        if (index == _state.value.audio) return
        audioWant = AudioCarry.want(_state.value.audioTracks.getOrNull(index)) // day 9 follow-up: Next keeps it
        audioNote = null
        // Day 25 (AudioSwitch): a session with every soundtrack changes the selection only; the picture, the position
        // and the session stay. Before its tracks are listed, or with one soundtrack, it reloads as before.
        if (everyAudio() && loadJob?.isActive != true && AudioSwitch.switch(player, index)) {
            _state.update { it.copy(audio = index) }
            Log.i(PlayLog.TAG, "audio $index by selection at=${player.currentPosition}")
            return
        }
        val at = seekBase() // day 14 review: a seek on its way is where the viewer is (replaceLoad)
        _state.update { it.copy(audio = index, loading = true) }
        replaceLoad(at, index)
    }

    /** Day 25: the playing native VOD session carries every soundtrack (`/hls`'s `audio_tracks`). */
    private fun everyAudio(): Boolean = _state.value.mode == Mode.VOD && session?.audioTracks == AudioSwitch.EVERY

    /**
     * Day 14 (docs/PLAY-NOW.md "Day 14: apps"): Audio and Subtitles reload through [loadJob], replacing the load on its
     * way as a seek or Try again does. They used to start theirs beside it: the replaced load waited out its playlist
     * (up to 90 s of "Getting it ready…") before SessionHandover saw it was no longer current and ended its session, an
     * ffmpeg on the NAS for nothing meanwhile. Cancelled now, SessionHandover ends that session at once.
     *
     * Day 14 review (P3): [at] is [seekBase], not position(). The load it cancels may be a seek's that had already taken
     * its spot from the pacer (StartPacer.onItsWay): [load] then finds nothing wanted, and position() is the stopped
     * player's old spot, so a change of Audio or Subtitles made then jumped the picture back there. (recover does the same
     * with pacer.target.)
     */
    private fun replaceLoad(at: Double, audio: Int) {
        loadJob?.cancel()
        loadJob = scope.launch {
            try {
                load(at, audio)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                _state.update { it.failed(e) }
            }
        }
    }

    fun setSubtitle(id: String?) {
        graph.settings.subtitleLanguage = id?.let { t -> _state.value.subtitleTracks.firstOrNull { it.id == t }?.language ?: "" } ?: "off"
        // Day 24 review: another track's wait is not this one's (SubtitleSwitch.changedNote).
        _state.update { it.copy(subtitle = id, note = if (it.subtitle != id) SubtitleSwitch.changedNote(it.note) else it.note) }
        // Day 24 P0 (the owner, on the Hisense TV: "why does it reload when I turn on the subtitles"): every track is
        // already on the media item, so this is a track selection. The picture, the position and the session stay.
        SubtitleSwitch.switch(player, _state.value.subtitleTracks, id)
        Log.i(PlayLog.TAG, "subtitles ${id ?: "off"} at=${player.currentPosition}")
    }

    /** Day 24 P0 (SubtitleSwitch.Fetch): a cold embedded track is read whole on the NAS first; said while the chosen one is. */
    private fun subtitleWait(track: String?, on: Boolean) {
        _state.update { it.copy(note = SubtitleSwitch.waitNote(it.note, it.subtitle, track, on)) }
    }

    private fun pickSubtitle(tracks: List<SubtitleTrack>): String? {
        val wanted = graph.settings.subtitleLanguage
        if (wanted == "off") return tracks.firstOrNull { it.forced }?.id
        if (wanted != null) tracks.firstOrNull { it.language == wanted }?.let { return it.id }
        return tracks.firstOrNull { it.forced }?.id
    }

    fun touch() {
        lastInputMs = SystemClock.elapsedRealtime()
        unattended = 0
    }

    // ----- Continuity

    private fun startTicker() {
        tickJob?.cancel()
        tickJob = scope.launch {
            while (isActive) {
                delay(500)
                if (!_state.value.active) continue
                val at = position()
                if (player.isPlaying) feed?.position(at)
                // Played on well past where its encoder stopped (day 6): a later stop is a new spot.
                if (player.isPlaying && encoderStop?.let { at > it + EncoderStop.AGAIN } == true) encoderStop = null
                if (!atEdge) unknownTick() // day 22 review A2: before edgeTick, which then sees its ask on the way
                val holds = EventEdge.holds(_state.value.mode == Mode.EVENT, openedUnknown, edge)
                if (player.isPlaying && holds) edgeTick(at)
                if (atEdge && holds) edgeWaitTick() // D12-12
                refresh()
                saveSoon(force = false)
                beat()
                nextAgainTick(at)
                creditsTick(at)
                PlayLog.tick(SystemClock.elapsedRealtime(), at, player.isPlaying, player.playbackParameters.speed) // D16-3
            }
        }
    }

    /** D16-1: the next episode's words asked again as the end nears ([EndCard.asksAgain]): a download moves on meanwhile. */
    private fun nextAgainTick(at: Double) {
        val s = _state.value
        val request = s.request ?: return
        val now = SystemClock.elapsedRealtime()
        if (!EndCard.asksAgain(s, s.duration - at, now - nextAskedAt)) return
        nextAskedAt = now
        scope.launch { findNext(request) }
    }

    /**
     * Day 19 (docs/PLAY-NOW.md "Day 19: apps", item 3): where this episode's closing credits start, asked near its end
     * ([EndCard.asksCredits], the web's ask), so the Up next card and the end's save come at the credits when the server
     * knows them ([EndCard.upNextLeft]). Unknown: the last 20 s, as before.
     * Native credits (docs/NATIVE-CREDITS.md): day 19 asked once per file and kept a failed or "not known yet" answer
     * for the rest of it, so a first episode still downloading never got its marker. Now an inconclusive answer is asked
     * again by [EndCard.asksCreditsNow] (one at a time, a minute apart, at most 10, not in the last 20 s) until a
     * terminal one ([EndCard.creditsTerminal]); an answer for an earlier viewing or another file is dropped.
     */
    private fun creditsTick(at: Double) {
        val s = _state.value
        val id = s.request?.media?.id ?: return
        val now = SystemClock.elapsedRealtime()
        val asking = creditsJob?.isActive == true
        if (!EndCard.asksCreditsNow(s, at, creditsDone, asking, creditsAsks, creditsAskedAt, now)) return
        creditsAsks++
        creditsAskedAt = now
        val viewing = creditsViewing
        creditsJob = scope.launch {
            val answer = api.creditsAnswer(id)
            if (viewing != creditsViewing || _state.value.request?.media?.id != id) return@launch // a late answer
            if (!EndCard.creditsTerminal(answer)) return@launch // not known yet, or no answer: asked again
            creditsDone = true
            val start = answer?.start?.takeIf { it.isFinite() } ?: return@launch // none found: the last 20 s
            _state.update { it.copy(creditsAt = start) }
        }
    }

    /** Progress to the server every 10 s while playing, and at once on pause, seek away or close. */
    private fun saveSoon(force: Boolean) {
        val request = _state.value.request ?: return
        if (replaying) return // day 11: the replay's own point comes once its load is in place
        val now = SystemClock.elapsedRealtime()
        if (!force && (!player.isPlaying || now - lastSaved < 10_000)) return
        val total = duration()
        val at = EndCard.watchPoint(_state.value, position(), total) // day 18: the end once Up next is due
        if (total <= 0 || (at < 1 && !force)) return
        lastSaved = now
        if (force) publishWatchNext(at, total)
        save(request.media.id, at, total) // D10-1: one at a time; a newer point replaces one still waiting (SaveLine)
    }

    private fun account() = graph.settings.username.lowercase()

    private fun nowSec() = System.currentTimeMillis() / 1000.0

    private fun learnClock(p: com.clearstream.android.api.Position) {
        if (p.serverTime > 0) serverClock = com.clearstream.android.api.ServerClock.Anchor.of(p.serverTime - nowSec())
    }

    /**
     * D9-3: one save, kept on the device first ([Unsent]) as it is seen, then put in line (D10-1, [SaveLine]): at most
     * one save is on its way, and a newer point for the file replaces one still waiting. The job is done once the
     * server answered this point or a newer one.
     */
    private fun save(mediaId: Long, at: Double, total: Double): Job {
        val point = Point(at, total, nowSec(), blind = blindMedia == mediaId)
        val account = account()
        graph.unsent.keep(account, mediaId, point)
        return saves.offer(Save(account, mediaId, point))
    }

    private val saves = SaveLine(CoroutineScope(SupervisorJob() + Dispatchers.IO)) { send(it) }

    /** Day 13 (D12-10): the server's point, asked once for the callers of one moment (PointAsk). */
    private val points = PointAsk({ SystemClock.elapsedRealtime() }) { api.position(it).also(::learnClock) }

    /**
     * D9-3: forgotten once the server has it; a refusal (the file gone) isn't kept. A save that went through means the
     * server answers again: what it missed goes up after it, on its own (the line moves on).
     *
     * D10-1: every save says when it was seen (`observed_at`, in the server's clock), as an unsent point does. Without
     * it the server stamped each save as it ran it, so requests held by a frozen server landed in any order and an
     * older point won (`routers/playback.py` `save` keeps the newer `updated_at`).
     */
    /**
     * R10-4: [Saves.observedAt] with the offset only once it is learnt. Day 11: learnt from any answer's `Date` header
     * too, so a save made before the first `server_time` of a run is stamped in the server's clock as well.
     */
    private fun stamp(point: Point): Double? = Saves.observedAt(point, knownOffset(), nowSec())

    private suspend fun send(save: Save) {
        val (account, mediaId, point) = save
        if (clearToSend(account, mediaId, point) != UnsentFlush.Clear.SEND) return
        try {
            api.savePosition(mediaId, point.position, point.duration, observedAt = stamp(point))
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            if (e !is ApiException || !Unsent.keepAfter(e.status)) graph.unsent.sent(account, mediaId, point)
            return
        }
        points.changed(mediaId) // day 13: the server's point moved
        graph.unsent.sent(account, mediaId, point)
        if (graph.unsent.all(account).isNotEmpty()) scope.launch(Dispatchers.IO) { sendUnsent() }
    }

    /**
     * D11-2: a blind point ([StartPoint]) asks the server's point first ([UnsentFlush.clear]). Behind a server point to
     * resume from, it is forgotten and not sent: the server keeps the point the start missed. Not behind it, it goes
     * (SEND), and this viewing's later points are no longer blind. Day 11 review: a 404/422 for the ask (the file gone)
     * forgets it too; any other failed ask keeps it, as a failed save is. Others: SEND, with no request.
     */
    private suspend fun clearToSend(account: String, mediaId: Long, point: Point): UnsentFlush.Clear {
        val clear = UnsentFlush.clear(mediaId, point) { points.get(it) } // day 13 (D12-10): one ask per Back (PointAsk)
        when (clear) {
            UnsentFlush.Clear.FORGET -> {
                Log.i(TAG, "blind point ${point.position} for $mediaId not sent: the server's point is further on, or the file is gone")
                graph.unsent.sent(account, mediaId, point)
            }
            UnsentFlush.Clear.SEND -> if (point.blind && blindMedia == mediaId) blindMedia = null
            else -> {}
        }
        return clear
    }

    /**
     * D9-3: this account's unsent points to the server, each with the time it was seen (`observed_at`, in the server's
     * clock), so a newer point another screen saved since wins there. Stops once the server can't be reached and keeps
     * the rest; the file playing is left to its own saves. Returns how many went up. Day 11 review: the loop is
     * [UnsentFlush.flush]; one file's failed check no longer holds back the others'.
     */
    suspend fun sendUnsent(): Int {
        if (flushing) return 0
        flushing = true
        try {
            val account = account()
            val playing = _state.value.request?.media?.id?.takeIf { _state.value.active }
            return UnsentFlush.flush(
                graph.unsent.all(account), playing, nowSec(),
                clear = { media, p -> clearToSend(account, media, p) },
                save = { media, p -> api.savePosition(media, p.position, p.duration, observedAt = stamp(p)); points.changed(media) },
                forget = { media, p -> graph.unsent.sent(account, media, p) },
            )
        } finally {
            flushing = false
        }
    }

    /** TV home screen "Continue watching" row (Android TV / Google TV). */
    private fun publishWatchNext(at: Double, total: Double) {
        val r = _state.value.request ?: return
        if (!graph.isTv) return
        scope.launch(Dispatchers.IO) {
            com.clearstream.android.tv.WatchNext.update(context, r.media.id, r.title, r.subtitle, r.artwork, at, total, r.episode != null)
        }
    }

    private suspend fun findNext(request: PlayRequest) {
        // Day 8: the server names the show's next episode on the NAS (/display `next`, docs/EPISODES.md "Day 8:
        // server"), matched by the catalog or not, never one still downloading: it wins. An older server, or none:
        // the catalog's episode list, as before.
        val shown = runCatching { api.display(request.media.id) }.getOrNull()
        // Day 16 (D16-1, D16-2): the episode right after this one first (`next_status`): one still downloading plays what
        // has arrived; one that can't play yet is said in words, and nothing goes on past it by itself.
        statusNext(shown, request.media.id)?.let { word ->
            if (_state.value.request?.media?.id == request.media.id) _state.update { it.copy(next = word.next, nextWords = word.words) }
            return
        }
        serverNext(shown?.next, request.media.id)?.let { next ->
            if (_state.value.request?.media?.id == request.media.id) _state.update { it.copy(next = next, nextWords = null) }
            return
        }
        // Day 9: the server said `next: null` (none on the NAS, or still downloading): no guess of our own.
        if (!ownNextAllowed(shown)) return
        var seriesId = request.seriesId
        var season = request.season
        var episode = request.episode
        if (seriesId == null || season == null || episode == null) {
            val d = shown ?: return
            if (d.kind != "series") return
            seriesId = seriesId ?: d.titleId
            season = season ?: d.season
            episode = episode ?: d.episode
        }
        if (seriesId == null || season == null || episode == null) return
        val inventory = runCatching { api.seriesEpisodes(seriesId) }.getOrNull() ?: return
        val next = nextEpisode(inventory.episodes, season, episode) ?: return
        if (_state.value.request?.media?.id != request.media.id) return
        _state.update {
            it.copy(next = NextUp(next.season, next.episode, next.title, next.mediaIds.first()),
                request = it.request?.copy(seriesId = seriesId, season = season, episode = episode))
        }
    }

    /**
     * Up next and Next: the next episode's file from the server, then its viewing. D19-2 ([NextFetch]): words on the
     * end card while the ask takes a while, and a failed ask (a NAS frozen past the 90 s read timeout, a 503) is asked
     * again until the NAS answers or the viewer acts ([cancelNext]: Watch again, Play/Pause; Close and another film end
     * the viewing). Before, it gave up silently and the card sat there for good. Day 19 review fixes: the asks stop
     * after [NextFetch.GIVE_UP_MS] and say so; the card's Next comes here again.
     */
    fun playNext(autoplayed: Boolean = false) {
        val current = _state.value.request ?: return
        val next = _state.value.next ?: return
        if (!autoplayed) touch()
        nextJob?.cancel()
        val v = viewing
        val mine = { viewing == v && _state.value.request?.media?.id == current.media.id }
        nextJob = scope.launch {
            val media = NextFetch.ask(
                fetch = {
                    try {
                        api.media(next.mediaId)
                    } catch (e: Exception) {
                        if (e !is kotlinx.coroutines.CancellationException) Log.i(TAG, "next episode ${next.mediaId}: ask failed ($e)")
                        throw e
                    }
                },
                mine = mine,
                say = { words -> _state.update { it.copy(nextWait = words) } },
                now = SystemClock::elapsedRealtime,
            )
            if (!mine()) return@launch
            // The NAS has no such file (the card's Next stays, as before), or no answer for GIVE_UP_MS (its words stay).
            media ?: return@launch
            play(PlayRequest(
                media, current.title, "S${next.season} E${next.episode}" + if (next.title.isNotBlank()) " · ${next.title}" else "",
                current.artwork, current.seriesId, next.season, next.episode, startAt = null,
                autoplayed = if (autoplayed) unattended + 1 else 0, audio = audioWant,
            ))
        }
    }

    /** D19-2: the viewer acted: an ask for the next episode still on its way is dropped, and its words with it. */
    private fun cancelNext() {
        // Day 19 review fixes: and NextFetch.GAVE_UP's words, left after the asks stopped (Watch again replays under them).
        if (nextJob?.isActive != true && _state.value.nextWait == null) return
        nextJob?.cancel()
        nextJob = null
        _state.update { it.copy(nextWait = null) }
    }

    private fun onEnded() {
        val s = _state.value
        val request = s.request ?: return
        val total = duration()
        finished = Replay.realEnd(position(), total) // day 11: Play from here is Replay
        if (total > 0) save(request.media.id, total, total)
        publishWatchNext(total, total)
        val automatic = s.next != null && graph.settings.autoplayNext
        val ask = automatic && EndCard.confirmNext(SystemClock.elapsedRealtime() - lastInputMs, unattended)
        _state.update { it.copy(ended = true, atEnd = finished, confirmNext = ask) } // day 12: the end card, at a real end (EndCard)
        // Day 13 (D12-17): the next episode was still downloading when this one started. It may have finished since:
        // the server's next is asked again, so the card offers it rather than saying it is on its way.
        // Day 16 (D16-2): and when the server's words said it can't play yet (downloading, missing).
        if (s.next == null && (request.onItsWay != null || s.nextWords != null)) scope.launch { findNext(request) }
        // Autoplay continues to an episode already in the library, and stops after 3 with no interaction.
        if (automatic && !ask) playNext(autoplayed = true)
    }

    // ----- Stopping

    /** Stops playback; the returned job is the closing save (D9-4: the title page asks the library after it). */
    fun stop(): Job? = stopInternal(save = true)

    private fun stopInternal(save: Boolean): Job? {
        viewing++
        val request = _state.value.request
        var saved: Job? = null
        if (save && request != null && _state.value.active && !replaying) { // day 11: not the old load's point
            val total = duration()
            val at = EndCard.watchPoint(_state.value, position(), total) // day 18: a close in the Up next card is the end
            if (total > 0 && at > 0) saved = save(request.media.id, at, total)
            if (total > 0 && at > 0) publishWatchNext(at, total)
        }
        loadJob?.cancel()
        recoverJob?.cancel()
        tickJob?.cancel()
        noticeJob?.cancel()
        nextJob?.cancel() // D19-2: Close, Back or another film; playNext's own play() comes here as its last step
        playOnJob?.cancel() // D19-7
        replacedNote = null
        player.stop()
        player.clearMediaItems()
        pausedAt = null // D19-7: after the stop's own onIsPlayingChanged
        endSession()
        eventStart = null
        atEdge = false
        stoppedOutside = false
        changedAt = null // D16b-1: the next viewing's load marks its own hand-over
        heldAt = null // Day 17: a real stop (Back) takes the notification away at once; play() holds it again
        loadPending = false // D17-1
        info = null
        _state.value = PlayerState()
        return saved
    }

    private fun endSession() {
        feed?.destroy()
        feed = null
        session?.let(::stopLater)
        session = null
    }

    /** `DELETE` for [s], sent whatever happens to the coroutine that let it go (endSession, SessionHandover, owned). */
    private fun stopLater(s: HlsSession) {
        if (s !== session) Log.i(TAG, "ending ${s.session}: no load will play it")
        scope.launch(NonCancellable + Dispatchers.IO) { api.stopHls(s.session) }
    }

    // ----- Leaving the app (day 10; docs/PLAY-NOW.md "Day 10: apps")

    /**
     * The app went to the background (MainActivity.onStop). With the film paused and not in Picture in Picture, its
     * native-VOD session is parked at once ([park]). A phone playing on in the background keeps it; a pause from the
     * notification later parks it then (Events.onPlayWhenReadyChanged).
     */
    fun left(pip: Boolean) {
        away = true
        if (!pip) park()
    }

    /**
     * The app is back (MainActivity.onStart). Nothing extra is asked: the held feed goes on, and its next fragment (or
     * the heartbeat once it plays) revives the parked session. If the NAS couldn't keep it, the 404 starts a new session
     * at the same spot (rebaseSession), and for [Leave.GRACE_MS] a reconnect says the leave's words ([note]).
     */
    fun cameBack() {
        away = false
        backAt = SystemClock.elapsedRealtime()
        parkedFor = null
        feed?.takeIf { it.isHeld }?.hold(false)
    }

    /**
     * `POST …/park` for the playing session, as the web player's `parkLeft`: the NAS frees its place, encoder and GPU at
     * once. The feed is held first, so no fragment request revives it out of sight, and the in-flight one is dropped
     * before the park can end it under the feed (which would read as a dead session and open a new one).
     */
    private fun park() {
        val s = session ?: return
        if (!Leave.parks(_state.value.mode, s.session, s.timeline, parkedFor, player.playWhenReady)) return
        parkedFor = s.session
        feed?.hold(true)
        Log.i(TAG, "parked ${s.session} on leaving the app")
        scope.launch(NonCancellable + Dispatchers.IO) { api.parkHls(s.session) }
    }

    /** Day 10: a reconnect just after coming back says the leave's words ([Leave.words]). */
    private fun note(text: String) = _state.update { it.copy(note = Leave.words(text, backAt, SystemClock.elapsedRealtime())) }

    private fun clearNote() = _state.update { it.copy(note = null) }

    private fun friendly(e: Throwable): String = when {
        e is ApiException && e.status == 0 -> "Can't reach your Static server. Check Tailscale, then try again."
        e is ApiException && e.status == 401 -> "Please sign in again."
        e is ApiException && e.status == 404 -> "This file is no longer in the library."
        e is ApiException && e.status == 422 -> "The server can't convert this file (${e.message})."
        else -> e.message ?: "Something went wrong."
    }

    /** HEVC is copied rather than converted when this device decodes it in hardware (saves NAS CPU). */
    private fun hevcDecoder(): Boolean = runCatching {
        MediaCodecList(MediaCodecList.REGULAR_CODECS).codecInfos.any { info ->
            !info.isEncoder && info.supportedTypes.any { it.equals(MimeTypes.VIDEO_H265, true) } &&
                (if (Build.VERSION.SDK_INT >= 29) info.isHardwareAccelerated
                else !info.name.startsWith("OMX.google.") && !info.name.startsWith("c2.android."))
        }
    }.getOrDefault(false)

    companion object {
        const val TAG = "Clearstream"
        const val METRIC = "CSMetric"
        const val BEAT_MS = 10_000L
        const val NOTICE_MS = 12_000L
        const val SOUND_MS = 10_000L
        /** D11-16: the words after a stop from outside the app (SessionPlayer.stop). */
        const val OUTSIDE_STOP = "Stopped outside the app. Press Play to go on."
    }
}

/**
 * Day 7 (PLAY-NOW.md "Day 7: apps"): `setAudio` and `skipDamage` set `loading`, and only the first start's first
 * frame (`pressedAt`) or a reload ready and paused cleared it, so the spinner turned for good over a film that played
 * on after a soundtrack change or "Skip ahead 1 minute". A frame on screen, or the picture moving, ends any load.
 */
object Spinner {
    fun shown(state: PlayerState): PlayerState = if (state.loading) state.copy(loading = false) else state
}

/**
 * U6-1 (day 6 user team; docs/PLAY-NOW.md "Day 6: a paused film stays paused after a restart"): every load set
 * `playWhenReady = true`, so a reconnect (a restarted server), a new session after its encoder stopped, another
 * screen, a seek outside an event session or an audio change resumed a film the viewer (or the system: Back to the
 * TV's home, headphones out, a call) had paused. Only a new viewing, or the viewer's own "go on" (Try again, Skip
 * ahead), plays by itself; any other load keeps what the player already had.
 */
object PauseKept {
    fun playWhenReady(fresh: Boolean, current: Boolean): Boolean = fresh || current

    /** Ready and paused after a load: its loading words ("Reconnecting…", busy, its encoder stopped) are no longer true. */
    fun readyNote(note: String?, at: Double): String? = note?.let { words(at) }

    fun words(at: Double) = "Ready. Paused at ${clock(at)}."
}

/**
 * Day 11 Android resume point (D11-13, docs/PLAY-NOW.md "Day 11: Android resume point"): the saved point a start begins
 * from. After a server freeze the title page's prefetch (`GET /api/playback/ID`, kept 60 s) was answered before the held
 * saves were written: 383.862, while the page showed the closing save's 431.619 ("12:48 left", TitleRefresh's D11-1
 * rule). The closing save's 204 had emptied the device's store, so Resume opened `hls?start=383.86` and its first save
 * wrote 384.107 over the server's point. A fresh ask can race the same way when Resume is pressed during the freeze.
 *
 * Now the page's point ([PlayRequest.known], with the file's `played_at` or this device's stamp) replaces the
 * [answer] when it is newer, by TitleRefresh's rule ([Unsent.newer]: by when each was seen; not from the future, not
 * over a week old, not a blind point behind it). A newer answer (another screen's save) wins, and so does an equally
 * old one. A point with no time (0) never wins over a heard answer (D11-2); D14-1: Continue watching's card carries its
 * `played_at` now ([com.clearstream.android.ui.CardPoint]), so a newer card beats an older answer. With no answer this returns
 * null: [StartPoint.pick] then takes the page's point as before, as a failed ask.
 */
object OpeningPoint {
    fun server(answer: com.clearstream.android.api.Position?, known: com.clearstream.android.api.Position?,
               offset: Double, nowSec: Double): com.clearstream.android.api.Position? {
        if (answer == null || known == null || known.duration <= 0) return answer
        // As a point of this device: Unsent.newer puts the offset back, so its stamp is the page's played_at.
        return Unsent.newer(answer, Point(known.position, known.duration, known.updatedAt - offset), offset, nowSec)
    }

    /**
     * Day 14 (D14-1, docs/PLAY-NOW.md "Day 14: Android fixes (device QA)"): how long a prefetched point (the title page's
     * or Home's `GET /api/playback/ID`) stands for the server's. Device QA: Home's card said "0:35 left" (235 s, saved by
     * another screen since), and the film started at 131.32 from a 47 s old title-page prefetch; the TV launcher's row,
     * which carries no point of its own, started at 73.70 with the server at 246. The playback info stays usable for
     * 60 s as before; the point is asked again once older than this, beside the subtitles' ask the start waits for anyway.
     */
    const val PREFETCH_POINT_MS = 10_000L

    fun prefetchUsable(ageMs: Long): Boolean = ageMs in 0 until PREFETCH_POINT_MS
}

/**
 * Day 11 review fixes (docs/PLAY-NOW.md "Day 11 review fixes: Android"): sending this device's unsent points. A blind
 * point (D11-2) is checked against the server's point first (`GET /api/playback/ID`). Any failure of that ask kept the
 * point and stopped the whole flush (`break`), so a file deleted since (404) held back every other file's unsent
 * progress from the device for up to a week, and a lasting 500 on one file did the same. Now the ask's answer decides
 * for that point alone ([check]), and the flush goes on to the next point unless the server can't be reached at all.
 */
object UnsentFlush {
    /**
     * A point's check: [SEND] it; [FORGET] it (a blind point behind the server's point, or the server refused the file:
     * 404/422, as [Unsent.keepAfter]); [KEEP] it for a later flush (the ask failed for this file only) and go on to the
     * next; or [UNREACHABLE]: keep it, and stop, since nothing else would go either.
     */
    enum class Clear { SEND, FORGET, KEEP, UNREACHABLE }

    /** [point] with the server's answer [server], or the ask's [failed] exception. */
    fun check(point: Point, server: com.clearstream.android.api.Position?, failed: Throwable?): Clear = when {
        !point.blind -> Clear.SEND
        failed is ApiException && failed.status == 0 -> Clear.UNREACHABLE
        failed is ApiException && !Unsent.keepAfter(failed.status) -> Clear.FORGET
        failed != null -> Clear.KEEP
        !StartPoint.overwrites(server, point) -> Clear.FORGET
        else -> Clear.SEND
    }

    /** [check] after asking the server's point ([ask]) for a blind point; any other point is SEND with no request. */
    suspend fun clear(media: Long, point: Point, ask: suspend (Long) -> com.clearstream.android.api.Position): Clear {
        if (!point.blind) return Clear.SEND
        val server = try {
            ask(media)
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            return check(point, null, e)
        }
        return check(point, server, null)
    }

    /**
     * [points] (oldest first) to the server, skipping the file [playing]. A stale point (over a week) is forgotten. A
     * refused save (404/422) is forgotten and the next goes; any other failed save stops the flush, as before. Returns how
     * many went up.
     */
    suspend fun flush(
        points: List<Pair<Long, Point>>,
        playing: Long?,
        nowSec: Double,
        clear: suspend (Long, Point) -> Clear,
        save: suspend (Long, Point) -> Unit,
        forget: (Long, Point) -> Unit,
    ): Int {
        var sent = 0
        for ((media, p) in points) {
            if (media == playing) continue
            if (Unsent.stale(p, nowSec)) { forget(media, p); continue }
            when (clear(media, p)) {
                Clear.SEND -> {}
                Clear.FORGET -> { forget(media, p); continue }
                Clear.KEEP -> continue
                Clear.UNREACHABLE -> break
            }
            try {
                save(media, p)
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                if (e is ApiException && !Unsent.keepAfter(e.status)) { forget(media, p); continue }
                break
            }
            forget(media, p)
            sent++
        }
        return sent
    }
}

/**
 * Day 13 review (docs/PLAY-NOW.md "Day 13 review fixes: Android"): a session `/hls` gave belongs to the load (or
 * renewal) that asked for it until the controller holds it as `session`, which `endSession` ends. Day 13 set `session`
 * only after the playlist answered, up to 90 s later ("Getting it ready…"): a Back, Try again or decoder retry meanwhile
 * cancelled the load, `endSession` saw no session, and the NAS's ffmpeg ran on with no `DELETE`. An Audio change, which
 * starts its load beside the old one, set its session over the old one's, and a playlist that never came left its
 * session behind the error card too.
 */
object SessionHandover {
    /**
     * Runs [work] for the session [s] its caller got. Cancelled or failed, [s] is ended ([end], once) and the error
     * goes on; done but no longer [current] (a newer load, Back), [s] is ended and the answer is null. Otherwise the
     * answer, and the caller takes [s] at once, with no suspension between: only it knows [s] until then, so nothing
     * else ends it twice, and it never ends the newer load's session.
     */
    suspend fun <S, R> prepare(s: S, current: () -> Boolean, end: (S) -> Unit, work: suspend () -> R): R? {
        val answer = try {
            work()
        } catch (e: Throwable) {
            end(s)
            throw e
        }
        if (!current()) {
            end(s)
            return null
        }
        return answer
    }
}
