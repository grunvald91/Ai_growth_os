# SOL-05 revision — motion, time display, acting and picture-independent sound

Follow-up to independent review of draft PR #651. The base remains accepted SOL-04.
This revision renders new picture and sound in Actions; it does not deploy or alter
ServGo runtime paths.

- Boarding is sampled independently of shot choice. The ground foot stays planted
  until the leading foot reaches the floor. The cushion supports the pelvis before
  the trailing foot lifts. The engine logs world coordinates, support order, knee
  bend direction and 3D intersections of cuboid limbs/shoes with car solids. Checks
  compare the pre-boarding walk and run against the accepted frame trace.
- The electronic watch stays on the wrist. Its display comes from the wearable
  object's validated 24-hour `displayTime` parameter in the renderer's wearable registry. The SOL-02 contract stays unchanged. The decoded H.264
  review measures projected display width and the contrast of all seven segment
  locations of each digit before the first hero line.
- The original narrator WAV is unchanged. The same local Silero hero voice produces
  three directs per phrase; the winning takes are selected by authored priority and
  fitting without trimming speech. The viseme proof and voiced-gap frames are included.
- The separate key Foley precedes an edited real recording of an unsuccessful
  gasoline Chevrolet V8 start. The exact source and hash, license and edits are in
  the catalog and attribution is also embedded in both MP4s. The recorded release
  is synchronized to the programmatic engine failure; there is no running-engine
  loop.
- Mood edits may alter validated intensity of their own sounds only. Playback timing,
  listener pan, supports, window bounds and mix are computed in code.

Run the dedicated Actions workflow. It includes a quick Node physics precheck,
full Chromium rendering, after-codec checks, review angles, four separate stems,
six retakes, a mono/no-music comparison, and source/timing evidence. Mono
measurements do not replace subjective listening.

## External sound credit
“Chev 350 failed start.wav” by lonemonk, https://freesound.org/people/lonemonk/sounds/123684/ ,
CC BY 4.0, https://creativecommons.org/licenses/by/4.0/ . Excerpted, downmixed,
resampled, edited in time and mixed in this film. All other non-dialogue media
are original procedural synthesis unless the generated catalog notes otherwise.
