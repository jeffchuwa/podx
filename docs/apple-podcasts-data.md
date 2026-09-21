# How Apple Podcasts stores transcripts

Notes from reverse-engineering the Podcasts app's local storage on macOS. Everything
here was verified against a real library; nothing is guessed. podx reads all of it
**read-only** and writes nothing back.

## Where the data lives

With `GC = ~/Library/Group Containers/243LU875E5.groups.com.apple.podcasts`:

- **Database** — `$GC/Documents/MTLibrary.sqlite`. A Core Data store in WAL mode, so
  `-wal` and `-shm` sit beside it. Expect a few hundred megabytes.
- **Transcript cache** —
  `$GC/Library/Cache/Assets/TTML/<Provider>/v4/xx/xx/xx/<uuid>/transcript_<trackId>.ttml-<trackId>.ttml`
  - `<Provider>` has been seen as `PodcastContent211` and `PodcastContent221`.
  - The same `trackId` can appear once under each provider, so deduplicate by trackId.

Both paths are inside a folder macOS protects with its privacy controls (TCC), so the
process reading them needs Full Disk Access. That permission is granted per
application: a terminal having it does not give a launcher app the same.

## Transcripts only exist after you open the panel

Apple generates transcripts server-side. A file appears in the local cache only once
the user opens the **Transcript** panel for that episode in the app.

The upstream source is
`https://podcasts.itunes.apple.com/itunes-assets/<identifier>?accessKey=<signature>`,
which returns 403 without a valid signature. podx therefore never downloads anything;
it waits for the app to populate the cache and reads what is there.

## Mapping a link to the database

An Apple Podcasts link looks like:

```
https://podcasts.apple.com/us/podcast/<slug>/id<collectionId>?i=<trackId>
```

It may also use the `podcasts://` scheme, omit the slug, or carry `i=` after other
query parameters. `podcasts://` is the form that actually raises the app — `open` hands
an `https://` link to the default browser instead.

- `<trackId>` is `ZMTEPISODE.ZSTORETRACKID`
- `<collectionId>` is `ZMTPODCAST.ZSTORECOLLECTIONID`

### ZMTEPISODE

| Column | Meaning |
| --- | --- |
| `ZSTORETRACKID` | integer; the primary lookup key |
| `ZTITLE`, `ZAUTHOR`, `ZITEMDESCRIPTIONWITHOUTHTML` | episode metadata |
| `ZPUBDATE` | Core Data timestamp: seconds since 2001-01-01 UTC, so `unix = ZPUBDATE + 978307200` |
| `ZDURATION` | float seconds |
| `ZLASTDATEPLAYED` | Core Data timestamp |
| `ZTRANSCRIPTIDENTIFIER`, `ZFREETRANSCRIPTIDENTIFIER`, `ZENTITLEDTRANSCRIPTIDENTIFIER` | relative cache paths |
| `ZPODCASTUUID` | joins to `ZMTPODCAST.ZUUID` |

A transcript identifier such as

```
PodcastContent221/v4/51/45/29/51452986-dabe-e4c0-e10b-094645bff9fd/transcript_1000760424370.ttml
```

corresponds to the local file
`$GC/Library/Cache/Assets/TTML/<that path>-<trackId>.ttml`.

### ZMTPODCAST

`ZTITLE`, `ZAUTHOR`, `ZSTORECOLLECTIONID`, and `ZSTORECLEANURL` (for example
`https://podcasts.apple.com/us/podcast/odd-lots/id1056200096`).

## TTML structure

```xml
<tt xmlns="http://www.w3.org/ns/ttml"
    xmlns:podcasts="http://podcasts.apple.com/transcript-ttml-internal"
    xmlns:ttm="http://www.w3.org/ns/ttml#metadata" xml:lang="en">
 <head><metadata/></head>
 <body dur="3055.609">
  <div begin="0.060" end="50:24.115">
   <p begin="0.060" end="10.440" ttm:agent="SPEAKER_1">
     <span begin="0.060" end="1.500" podcasts:unit="sentence" xml:lang="en">
       <span begin="0.060" end="0.140" podcasts:unit="word">Hey</span>
       <span podcasts:unit="word">there,</span>
     </span>
   </p>
```

- One `<p>` is one spoken paragraph. `ttm:agent` carries the speaker label
  (`SPEAKER_1`, and so on) and may be absent.
- A paragraph contains sentence spans, and each sentence contains word spans. There is
  **no whitespace between the words**, so they must be joined with a single space.
- Times come in mixed formats and all of them have to be handled: `S.mmm`, `SS.mmm`,
  `M:SS.mmm`, `MM:SS.mmm`, `H:MM:SS.mmm`. TTML offset-time (`12.5s`, `300ms`, `2m`,
  `1h`) also appears.
- Parse namespace-aware, matching `{ns}tag`. Splitting the XML with regexes will break.
- Every cached file observed so far is `xml:lang="en"`, but the language is read from
  the file and recorded in the exported header rather than assumed.

## Database access rules

- Open read-only: `sqlite3.connect(f"file:{path}?mode=ro", uri=True)`. The Podcasts app
  may be running at the same time; a read-only connection to a WAL database is safe.
- On `database is locked`, retry three times half a second apart. As a last resort,
  copy `.sqlite`, `-wal` and `-shm` to a temp directory and open the copy.
- Never write to the database, and never modify anything in the cache directory.
- Pre-flight the first open in a subprocess with a timeout. If the permission dialog is
  unanswered — the screen is locked, or the app is in the background — `open()` blocks
  forever, and without the pre-flight a job just hangs with no output at all.
