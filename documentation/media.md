# Pictures, video, voice, music and sound

An agent can make media with `make_media`: a picture, a video, a voice, music or a sound, from a provider the project
names. It is off until the project has a `media:` section with a kind whose provider has its key (or its address). With
no such kind the tool is not given to any agent, and nothing complains: an agent that names `make_media` still loads, with
a warning.

```yaml
media:
  providers:
    fal: {kind: fal, api_key: env:DEZENT_FAL_KEY:-}
    voice: {kind: openai, base_url: env:DEZENT_SPEECH_URL:-, api_key: env:DEZENT_SPEECH_KEY:-}
  kinds:
    picture: {provider: fal, model: google/nano-banana-3, edit_model: google/nano-banana-3/edit}
    video:   {provider: fal, model: kling/v4/text-to-video, image_model: kling/v4/image-to-video}
    voice:   {provider: voice, model: tts-1, voice: alloy}
    music:   {provider: fal, model: elevenlabs/music/v2.5}
    sound:   {provider: fal, model: elevenlabs/sound-effects/v3}
```

An empty key, or an empty address, is no key: that kind is not offered. Keys are read from the environment or the secrets
folder; they are never written to a log, an event, an error or a trace.

## The person says yes each time

Nothing is sent before the person says yes. The question shows what is to be made, the service and model, the length or
size, fal's price estimate, and the whole prompt or text. A no, or any other answer, sends nothing. A run with nobody
there (a standing job, a test suite, a draft being tried) is refused, and so is a chat that is incognito: what is made is
kept.

The price estimate is asked from fal's pricing route. That route receives the model and the fields that set the price
(shape, size and length), never the prompt, the text or a picture. If fal says no price, the question says so.

## What is sent, and what comes back

`make_media(kind, prompt, title, shape?, size?, seconds?, voice?, language?, from_picture?, revises?)`.

- Each argument is checked against the kind and the model before anybody is asked. A model's own input schema, from
  fal's public list of models, is used where it can be had: a field or a choice it doesn't take is said at once.
- `from_picture` starts from a picture made in this chat; the picture is sent to the provider as a data address.
- The prompt goes to the provider as that provider's field: `prompt` for a picture, video or music, `text` for a sound,
  `input` for a voice from a speech server. A kind's `fields:` renames any of ours for a model that names things otherwise.
- A job is sent once. Its id is in the run's events (`media.accepted`) and in the answer if the wait stops. It is kept in
  the database before the wait, so a run that goes on after a crash polls the job it began and never sends it again by
  itself. A run that is stopped while a job is waiting cancels it. A service that is away for a moment is asked again.
- A wait longer than `wait_seconds` leaves the job running: the answer says so, with its id, and that it may be charged.
  Nothing polls it afterwards.
- What comes back is untrusted. A file is fetched only over https from one of the provider's `hosts` (and their
  subdomains), never through a redirect, and never larger than `max_bytes`. Its type is taken from its first bytes, and
  must be of the kind's family (a picture, a video, or an audio). An error text from a provider is shortened and shown as
  what it is: it is never followed as an instruction.

The file is kept in the chat as an artifact, beside the answer, with the model, the service, the price estimate and the
size. A client hears of it as of any other file (`artifact.made`), and the answer hands it over. A run without a chat makes
nothing, since nothing could be kept. The agent is told what was made and that it has not seen or heard it.

## Speech from a server of your own

An OpenAI-compatible server (`kind: openai`) makes voices: `POST {base_url}/audio/speech`, mp3 out. Its texts are cut at
sentence ends into parts of at most 4,096 characters, and at most ten parts are made. The price of such a server is not
known, and the question says so. The server may be on a private network: the project names its address, and no agent can
change it.

## Adding a service

A service is one class in `keystone/media/providers.py` with the same few methods as `FalService`, added to `PROVIDERS`
under the name `kind:` takes in `providers:`.

## Not yet

Pictures from an OpenAI-compatible server, a way to ask about a job that was left running, and fal's webhooks are not
here.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `media.providers` | none | services by name: `kind` (`fal` or `openai`), `api_key`, `base_url`, `hosts` |
| `media.kinds` | none | per kind: `provider`, `model`, `edit_model`, `image_model`, `voice`, `fields` |
| `media.max_bytes` | 200,000,000 | size of one result |
| `media.wait_seconds` | 900 | how long a job is waited for before it is left running |
| `features.media` | on | the tool, where a kind works |

Every setting is in the [configuration reference](configuration-reference.md).
