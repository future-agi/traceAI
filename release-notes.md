:robot: I have created a release *beep* *boop*
---


<details><summary>traceai-a2a: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-a2a-v0.1.1...traceai-a2a-v0.1.2) (2027-01-01)


### Bug Fixes

* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-ag2: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-ag2-v0.1.0...traceai-ag2-v0.1.1) (2027-01-01)


### Features

* zero-code auto-instrumentation release ([6a3cc76](https://github.com/future-agi/traceAI/commit/6a3cc7681afdb7072e5599894ed7f12a35efb884))
</details>

<details><summary>traceai-ag2-classic: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-ag2-classic-v0.1.0...traceai-ag2-classic-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
</details>

<details><summary>traceai-agentscope: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-agentscope-v0.1.0...traceai-agentscope-v0.1.1) (2027-01-01)


### Features

* **privacy:** apply the hide settings to spans that libraries write themselves ([8df7378](https://github.com/future-agi/traceAI/commit/8df7378934da8992c1bda7909da8deecb9701802))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **core:** take the content names of more packages and keep register() settings on copies ([126c5ae](https://github.com/future-agi/traceAI/commit/126c5ae7fa13d0c7db37fe8e929c7f8e3a1215cc))
* use compare range for release notes, pin AgentScope 2.0.12/2.0.13, preserve colliding C# tag values, and honor FI_TRACES_URL ([#885](https://github.com/future-agi/traceAI/issues/885)) ([af9b326](https://github.com/future-agi/traceAI/commit/af9b326636edfdf451603df6669d6279fd687e3c))


### Documentation

* say which packages and versions the hide settings were tested with ([ceb5710](https://github.com/future-agi/traceAI/commit/ceb5710b4b66b71807a844479704ce0fb88a9e31))
</details>

<details><summary>traceai-agno: 0.2.4</summary>

## [0.2.4](https://github.com/future-agi/traceAI/compare/traceai-agno-v0.2.3...traceai-agno-v0.2.4) (2027-01-01)


### Bug Fixes

* **agno:** trace agents when agno.workflow cannot be imported ([65e6fa9](https://github.com/future-agi/traceAI/commit/65e6fa901fed4c8dec64b52b6971f211e57edca7))
* **agno:** trace agents when agno.workflow cannot be imported ([5ce1304](https://github.com/future-agi/traceAI/commit/5ce1304ae1420b55e0e21c553c2d5ea1c163ca19))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** follow a 307 or 308 on the same host ([6ea38b3](https://github.com/future-agi/traceAI/commit/6ea38b3784e2bd7393c5f7bf6040fd9087fc3443))
* **python:** follow redirects of the collector on the same host and report others as a failed export ([5fca3e9](https://github.com/future-agi/traceAI/commit/5fca3e92b3e3ff7bb5fa57ae1d8f81dc9ca83e9a))
* **python:** report a redirect answer as a failed export ([956f850](https://github.com/future-agi/traceAI/commit/956f8502477af922e215eec86ad68ff1a20f2001))
* **python:** send keys only to the configured host ([2b6a47f](https://github.com/future-agi/traceAI/commit/2b6a47fe5c05e8a58da3e2c8cce3db36ed357b25))
</details>

<details><summary>traceai-anthropic: 0.1.15</summary>

## [0.1.15](https://github.com/future-agi/traceAI/compare/traceai-anthropic-v0.1.14...traceai-anthropic-v0.1.15) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* **anthropic,langchain:** nest AsyncMessages under LangChain, serialize messages to JSON, and propagate tool errors ([#856](https://github.com/future-agi/traceAI/issues/856)) ([44956f0](https://github.com/future-agi/traceAI/commit/44956f002f1fab4bd06e163cfdbed17bd066e3ef))
* **anthropic,vertexai:** trace beta messages and enforce image attribute settings ([#884](https://github.com/future-agi/traceAI/issues/884)) ([ef6eb91](https://github.com/future-agi/traceAI/commit/ef6eb910c12f8792a44ad0ae5f16150c3e407846))
* **anthropic:** input.value leaves out credentials and extra query values ([edc119b](https://github.com/future-agi/traceAI/commit/edc119bf0d946bcf53beb63497a2a7c9267d1a50))
* **anthropic:** never let the reading of a request change the call ([d08b01d](https://github.com/future-agi/traceAI/commit/d08b01d3d25c55ab1d55e42da15ef8b79388f950))
* **anthropic:** preserve multi-message history in input.value ([#917](https://github.com/future-agi/traceAI/issues/917)) ([fb84804](https://github.com/future-agi/traceAI/commit/fb84804e63f3cc7f3b3f241e40c95ecfa31a8c93))
* **anthropic:** read messages with their own text as messages ([bfa90f1](https://github.com/future-agi/traceAI/commit/bfa90f180a088614cd58325c780e216833a08b78))
* **anthropic:** read only the values that an object holds ([134e0ec](https://github.com/future-agi/traceAI/commit/134e0ec4617c3d8d7f5ceaf1656d5b5542e99862))
* **anthropic:** record application objects with their text ([09c9081](https://github.com/future-agi/traceAI/commit/09c90813a189bec227e3565480f8e9339769d133))
* **anthropic:** record application objects with their text ([667f893](https://github.com/future-agi/traceAI/commit/667f8930cf5067e0633c7b5b882ff20c7605f172))
* **anthropic:** record input and async answers as text ([25086a1](https://github.com/future-agi/traceAI/commit/25086a1da08cdb78ab59ecb9fb78f31076d72454))
* **anthropic:** record input and async answers as text ([a6087ff](https://github.com/future-agi/traceAI/commit/a6087ffeb70efc4c00a7af8acffa6de8ae3124f5))
* **anthropic:** record pydantic models of the application with their text ([b8dad63](https://github.com/future-agi/traceAI/commit/b8dad6307b91bea2257aa389f2d9c300931e67d3))
* **anthropic:** record the body, query and timeout options of a request again ([43476f6](https://github.com/future-agi/traceAI/commit/43476f6b308f9e58284163deb6693d5c989e24c6))
* **anthropic:** record the other values next to one that cannot be read ([2f43e62](https://github.com/future-agi/traceAI/commit/2f43e622fd93270a62d7bcb57c3302d5da191e9e))
* **anthropic:** record the system prompt with the prompts only ([944b290](https://github.com/future-agi/traceAI/commit/944b2903da2771d7b445a71d90cd20812b39c339))
* **anthropic:** trace messages.stream, messages.parse and beta event streams ([583aecb](https://github.com/future-agi/traceAI/commit/583aecb6434013f98d57ac352ca0294739dbb153))
* **anthropic:** trace messages.stream, messages.parse and beta event streams ([93ae744](https://github.com/future-agi/traceAI/commit/93ae744c206d559cb1e584cac410a9c93c039ea1))
* **anthropic:** write only the type of a key that is a tuple or an object ([56d6ec3](https://github.com/future-agi/traceAI/commit/56d6ec39656b1356965001027d9e090a49e8d193))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **privacy:** apply the input text settings to prompts in the request parameters ([afb4795](https://github.com/future-agi/traceAI/commit/afb4795a094048d8b5ca1ad17960e4e043c81424))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))


### Documentation

* **anthropic:** name what only the SDK's own span records ([35c0e2a](https://github.com/future-agi/traceAI/commit/35c0e2a9dabe5bf2b4ce792a8d7253cd05f837a0))
* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
</details>

<details><summary>traceai-autogen: 0.2.3</summary>

## [0.2.3](https://github.com/future-agi/traceAI/compare/traceai-autogen-v0.2.2...traceai-autogen-v0.2.3) (2027-01-01)


### Bug Fixes

* **autogen:** one span per tool call, whatever the tool returns ([e4cc064](https://github.com/future-agi/traceAI/commit/e4cc0644cb7a42b8a946a8b1bc99f4371ab87389))
* **autogen:** report the model on agent spans for current autogen-ext clients ([2cd7d4f](https://github.com/future-agi/traceAI/commit/2cd7d4f6bb5e18db52ea03fbdae6104abb1a07f2))
* **autogen:** report the model on agent spans for current autogen-ext clients ([69a47c0](https://github.com/future-agi/traceAI/commit/69a47c0c41ae52b3243db0249a930d5291f093a9))
* **autogen:** trace the tools AgentChat agents run ([0638062](https://github.com/future-agi/traceAI/commit/0638062be62ce0b70ebda405284a8f82c7332b66))
* **autogen:** trace the tools AgentChat agents run ([56d1865](https://github.com/future-agi/traceAI/commit/56d1865ae6b10c0b800f34767fbc1d9b711207c5))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))


### Documentation

* **autogen:** say which tool calls have a span ([5fd1abb](https://github.com/future-agi/traceAI/commit/5fd1abb386c51db04fc0b6eb5b2751215fc668a5))
* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
</details>

<details><summary>traceai-bedrock: 0.1.14</summary>

## [0.1.14](https://github.com/future-agi/traceAI/compare/traceai-bedrock-v0.1.13...traceai-bedrock-v0.1.14) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* **bedrock,portkey,vertexai:** record the request fields of agent, gateway and raw calls ([5e265d2](https://github.com/future-agi/traceAI/commit/5e265d2003c2fe08f3d8038dd42b64b8df0ce64c))
* **bedrock,portkey:** record members whose names only look like credentials ([6fd2bca](https://github.com/future-agi/traceAI/commit/6fd2bcabfa450c4ca1abf2f497348ee8c1a00f58))
* **bedrock:** keep long conversations within the attribute limit of a span ([4c473fc](https://github.com/future-agi/traceAI/commit/4c473fc522eda52a9f0b73e7504de4c8685fdff5))
* **bedrock:** keep the model of long conversations and record every content field as input ([b17a54d](https://github.com/future-agi/traceAI/commit/b17a54dc06eadc37ba1afa59f49058c2b782467a))
* **bedrock:** keep the request parameters as they were ([51845bf](https://github.com/future-agi/traceAI/commit/51845bf21df8def1e191336ebe0f23492459dc00))
* **bedrock:** keep the status of an intervening guardrail OK ([eb9e6d8](https://github.com/future-agi/traceAI/commit/eb9e6d848db306b2a906d2e881356142f3e806da))
* **bedrock:** preserve agent stream output and finish on close ([#340](https://github.com/future-agi/traceAI/issues/340)) ([991a35e](https://github.com/future-agi/traceAI/commit/991a35e7c8338b8be9295fd8c5643fe5f140f895))
* **bedrock:** record every response shape and Converse tool calls ([55ab427](https://github.com/future-agi/traceAI/commit/55ab427e6535a0952b224c79e39aaa61c7135f00))
* **bedrock:** record every response shape and Converse tool calls ([05491d5](https://github.com/future-agi/traceAI/commit/05491d57a24b3265a93c376499f192ae6fcee257))
* **bedrock:** record the arguments of invoke_agent under their names ([a624e0f](https://github.com/future-agi/traceAI/commit/a624e0f92c461c89d5c8d75fad9595844a5f6b25))
* **bedrock:** record the tool calls of an answer while the span has room ([6599b41](https://github.com/future-agi/traceAI/commit/6599b41897cc62f7868f8f75eb784ac20f841ebe))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** Hugging Face stream text, Ollama second await, Bedrock guardrail status ([365d619](https://github.com/future-agi/traceAI/commit/365d619f6949438c202247708ee05b7ef6ecf133))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
</details>

<details><summary>traceai-cerebras: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-cerebras-v0.1.2...traceai-cerebras-v0.1.3) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **cerebras:** complete native Python tracing contracts ([#361](https://github.com/future-agi/traceAI/issues/361)) ([60e690b](https://github.com/future-agi/traceAI/commit/60e690ba8ab8098d446881a8558972c560545d7d))
* **cerebras:** complete native Python tracing contracts ([#361](https://github.com/future-agi/traceAI/issues/361)) ([3aedc77](https://github.com/future-agi/traceAI/commit/3aedc777297ffdad360f18b96b0bfe10f139c738))
* Python install names and LiteLLM version selectors ([#701](https://github.com/future-agi/traceAI/issues/701)) ([8cdc109](https://github.com/future-agi/traceAI/commit/8cdc10995200f0d90bb10f28e40e204d5da3e92d))
* **python:** end the span of a stream that the program drops ([d69cc06](https://github.com/future-agi/traceAI/commit/d69cc06d06ad8c523d7815ad48fc62706ba04469))
* **python:** end the span of a stream that the program drops ([e037b90](https://github.com/future-agi/traceAI/commit/e037b90efe53c2d0464bbe25f6e14b247ce042ee))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
</details>

<details><summary>traceai-chromadb: 0.2.1</summary>

## [0.2.1](https://github.com/future-agi/traceAI/compare/traceai-chromadb-v0.2.0...traceai-chromadb-v0.2.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))
</details>

<details><summary>traceai-cohere: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/traceai-cohere-v0.1.3...traceai-cohere-v0.1.4) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **cohere:** read only the values that an object holds ([024449a](https://github.com/future-agi/traceAI/commit/024449a121a0bb9c0ad2863373c853203ece842e))
* **cohere:** record a model with a serializer as it is sent ([0d57dd9](https://github.com/future-agi/traceAI/commit/0d57dd959b01e013809d0e58e8ce0a89e07ca6fb))
* **cohere:** record a model with what its model_dump() gives ([ab5ba79](https://github.com/future-agi/traceAI/commit/ab5ba79388aff7821eee966f75fc76832cfffd88))
* **cohere:** record application objects with their text ([b3d9cd3](https://github.com/future-agi/traceAI/commit/b3d9cd319f70155b3d51967076eebac65e8a0f63))
* **cohere:** record application objects with their text ([8ef2e8d](https://github.com/future-agi/traceAI/commit/8ef2e8db321191a4e83f745f27d3b484dfefdec9))
* **cohere:** record models as they are sent and read lazy messages ([f3852c2](https://github.com/future-agi/traceAI/commit/f3852c2edf1a20140445df4bb8f15247bca490bb))
* **cohere:** record SQLModel objects as they are sent and keep the text of the history ([ee53668](https://github.com/future-agi/traceAI/commit/ee53668510de837aeb1585875827d87c1658c833))
* **cohere:** record values of a request without loading anything ([5ebb3d5](https://github.com/future-agi/traceAI/commit/5ebb3d53e18c1a54ad419f41a80b19eeb0d90a85))
* **cohere:** trace v2 clients and async chat streams ([#938](https://github.com/future-agi/traceAI/issues/938)) ([60ea7eb](https://github.com/future-agi/traceAI/commit/60ea7ebc63d0fa2122d6c9f17ae835e14d3ac2a2))
* **instrumentors:** apply hide settings to provider-specific attributes ([eb01bb0](https://github.com/future-agi/traceAI/commit/eb01bb029137ec4a12de39d695b5a8592d2cefa2))
* **instrumentors:** apply hide settings to provider-specific attributes ([a54447f](https://github.com/future-agi/traceAI/commit/a54447f19347f45024ed7d094f3f6597d774baef))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-cognee: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-cognee-v0.1.2...traceai-cognee-v0.1.3) (2027-01-01)


### Features

* **privacy:** apply the hide settings to spans that libraries write themselves ([8df7378](https://github.com/future-agi/traceAI/commit/8df7378934da8992c1bda7909da8deecb9701802))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **core:** take the content names of more packages and keep register() settings on copies ([126c5ae](https://github.com/future-agi/traceAI/commit/126c5ae7fa13d0c7db37fe8e929c7f8e3a1215cc))
* **python:** five integrations need fi-instrumentation-otel 1.5.3 or later ([ff6fc34](https://github.com/future-agi/traceAI/commit/ff6fc34fbc997f55264377e7a7c348bd98e24512))


### Documentation

* say which packages and versions the hide settings were tested with ([ceb5710](https://github.com/future-agi/traceAI/commit/ceb5710b4b66b71807a844479704ce0fb88a9e31))
</details>

<details><summary>traceai-crewai: 0.1.12</summary>

## [0.1.12](https://github.com/future-agi/traceAI/compare/traceai-crewai-v0.1.11...traceai-crewai-v0.1.12) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **crewai:** export session.id set by the application ([dd999f9](https://github.com/future-agi/traceAI/commit/dd999f9eb457d52220741567c3cd61fe86209200))
* **crewai:** export session.id set by the application ([ea0abe6](https://github.com/future-agi/traceAI/commit/ea0abe61b0571d3f9081055937bb2819b42ed9f0))
* **crewai:** support Python 3.13 ([ea6bb02](https://github.com/future-agi/traceAI/commit/ea6bb02c9cf31082d0f730b9774f8c38f3aedc3d))
* **crewai:** support Python 3.13 (TH-8846) ([5544b58](https://github.com/future-agi/traceAI/commit/5544b583df76954aa3a595de79e733558af6c62c))
* **python:** five integrations need fi-instrumentation-otel 1.5.3 or later ([ff6fc34](https://github.com/future-agi/traceAI/commit/ff6fc34fbc997f55264377e7a7c348bd98e24512))
</details>

<details><summary>traceai-deepseek: 0.1.5</summary>

## [0.1.5](https://github.com/future-agi/traceAI/compare/traceai-deepseek-v0.1.4...traceai-deepseek-v0.1.5) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **minimax,xai,deepseek:** export dropped streams and leave every call as it is ([0c00570](https://github.com/future-agi/traceAI/commit/0c00570d66c58aab7236e8ed0b25e73e65bb6cf4))
* **minimax,xai,deepseek:** keep the SDK stream interface and record cancelled calls ([52702cf](https://github.com/future-agi/traceAI/commit/52702cf01f695a74b6b491a9b586f4845ca9bf32))
* **minimax,xai,deepseek:** keep the SDK stream interface and record cancelled calls ([049312b](https://github.com/future-agi/traceAI/commit/049312b4931cc942d85c923e844545f8adb2165e))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-discoveryengine: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-discoveryengine-v0.1.1...traceai-discoveryengine-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **discoveryengine:** complete v1 semantic tracing coverage ([#377](https://github.com/future-agi/traceAI/issues/377)) ([d3d4bd8](https://github.com/future-agi/traceAI/commit/d3d4bd853d6250173baf8d8621e41767aee035f7))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
</details>

<details><summary>traceai-dspy: 0.1.12</summary>

## [0.1.12](https://github.com/future-agi/traceAI/compare/traceai-dspy-v0.1.11...traceai-dspy-v0.1.12) (2027-01-01)


### Bug Fixes

* **dspy:** trace lifecycle callbacks and restore instrumentation cleanly ([#378](https://github.com/future-agi/traceAI/issues/378)) ([4503b70](https://github.com/future-agi/traceAI/commit/4503b701d93badd1f734f3c11a49ac075cf97297))
</details>

<details><summary>traceai-elevenlabs-agents: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-elevenlabs-agents-v0.1.1...traceai-elevenlabs-agents-v0.1.2) (2027-01-01)


### Features

* **fi-instrumentation:** add a shared conversation transcript policy ([88a8469](https://github.com/future-agi/traceAI/commit/88a846977f3404fe1f982a89f13da15f51ed4021))
* **fi-instrumentation:** add a shared conversation transcript policy ([e5f04d7](https://github.com/future-agi/traceAI/commit/e5f04d770d675dd42e5edb16b97217332b4d0184))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **elevenlabs-agents:** map RAG retrieval attributes cleanly ([#501](https://github.com/future-agi/traceAI/issues/501)) ([186de5c](https://github.com/future-agi/traceAI/commit/186de5c1d55fd5d60fb23e47c0183f76585502a5))
* **fi-instrumentation:** keep the transcript policy out of package imports ([18bf7da](https://github.com/future-agi/traceAI/commit/18bf7da827f9d038db9e1eb5321dae4a7bc0900f))
* **python:** follow redirects of the collector on the same host and report others as a failed export ([5fca3e9](https://github.com/future-agi/traceAI/commit/5fca3e92b3e3ff7bb5fa57ae1d8f81dc9ca83e9a))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
* **python:** report a redirect answer as a failed export ([956f850](https://github.com/future-agi/traceAI/commit/956f8502477af922e215eec86ad68ff1a20f2001))
* **python:** send keys only to the configured host ([2b6a47f](https://github.com/future-agi/traceAI/commit/2b6a47fe5c05e8a58da3e2c8cce3db36ed357b25))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-exa: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-exa-v0.1.0...traceai-exa-v0.1.1) (2027-01-01)


### Features

* **exa:** capture bounded response previews and reported costs ([#371](https://github.com/future-agi/traceAI/issues/371)) ([498292c](https://github.com/future-agi/traceAI/commit/498292ccfa7aa5701827ddcacc3a9e30291a94ec))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
</details>

<details><summary>traceai-firecrawl: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-firecrawl-v0.1.1...traceai-firecrawl-v0.1.2) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* say which settings uploads follow ([8685397](https://github.com/future-agi/traceAI/commit/8685397404f78b89dfbc762d5f91281bffdca0ce))
</details>

<details><summary>traceai-fireworks: 0.1.5</summary>

## [0.1.5](https://github.com/future-agi/traceAI/compare/traceai-fireworks-v0.1.4...traceai-fireworks-v0.1.5) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **privacy:** hide audio parts of chat input with the input settings ([9395fff](https://github.com/future-agi/traceAI/commit/9395fff7a869b7bbabe65de58e801053677d2994))
* **privacy:** hide audio parts of chat input with the input settings ([0e9b7a1](https://github.com/future-agi/traceAI/commit/0e9b7a194659e1be61fe2fb07895e928622ffed8))
</details>

<details><summary>traceai-google-adk: 0.2.0</summary>

## [0.2.0](https://github.com/future-agi/traceAI/compare/traceai-google-adk-v0.1.7...traceai-google-adk-v0.2.0) (2027-01-01)


### Features

* **google-adk:** say at the start that content is recorded ([46311d4](https://github.com/future-agi/traceAI/commit/46311d42a3604de5bab692691877964cef0d3983))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **google-adk:** capture payloads by default and map native session/user ids (TH-16767) ([4dc46e0](https://github.com/future-agi/traceAI/commit/4dc46e0ab3d9864c97e30aabcdffce6136120e20))
* **google-adk:** capture payloads by default and propagate native session/user IDs (TH-16767, TH-16768, TH-16769) ([34f0877](https://github.com/future-agi/traceAI/commit/34f0877cb871af374776e4c6b3050933c40f26a9))
* **google-adk:** capture payloads inside adapter, respect opt-outs, and preserve native user_id ([4c98846](https://github.com/future-agi/traceAI/commit/4c98846ef1545b6a04a99370f9fa3ceec3445ec6))
* **google-adk:** content settings of ADK and OpenTelemetry reach every part of a span ([acdf068](https://github.com/future-agi/traceAI/commit/acdf068f1b0f7ab5faca433aa7a47964d25e456e))
* **google-adk:** need fi-instrumentation-otel 1.5.3 or later ([b7b78ab](https://github.com/future-agi/traceAI/commit/b7b78ab8d3d8ef6ccec8e715a0ae4a6a00c0d547))
</details>

<details><summary>traceai-google-genai: 0.1.6</summary>

## [0.1.6](https://github.com/future-agi/traceAI/compare/traceai-google-genai-v0.1.5...traceai-google-genai-v0.1.6) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **google-genai:** include thinking tokens in streamed output usage ([5545aed](https://github.com/future-agi/traceAI/commit/5545aed60a672d77cd5898c675266dcce426ffa5))
* **google-genai:** include thinking tokens in streamed output usage ([f314dbc](https://github.com/future-agi/traceAI/commit/f314dbcd5ccb34cc47264c02df5440ac73bbfa58))
* **google-genai:** keep the system instruction in the request parameters ([45a88a6](https://github.com/future-agi/traceAI/commit/45a88a654d57ac8767e1b221a5e64f4f9959a165))
* **google-genai:** record a Python function given as a tool by its name ([1e151ed](https://github.com/future-agi/traceAI/commit/1e151ed40326cc8048fb0078ab8599459af5e4b4))
* **google-genai:** record a Python function given as a tool by its name ([72f8fee](https://github.com/future-agi/traceAI/commit/72f8fee1a22727afa4d11a42d96198661ef4ee28))
* **google-genai:** record dict forms of the system instruction ([5a012d1](https://github.com/future-agi/traceAI/commit/5a012d19d6d728be25972786b1a2cc7b921d04f8))
* **google-genai:** record the model of failed requests and end cancelled calls ([558b198](https://github.com/future-agi/traceAI/commit/558b1987f0d36f6edfbb5fc66774eccc549cb3a7))
* **google-genai:** record the model of failed requests and end cancelled calls ([4eeb252](https://github.com/future-agi/traceAI/commit/4eeb25266d419c7f5d990b61c58a04f3ebe473c6))
* **google-genai:** trace embeddings caches and interactions ([#374](https://github.com/future-agi/traceAI/issues/374)) ([8ad8306](https://github.com/future-agi/traceAI/commit/8ad8306c44d77cac679846cbbf950d5f831140f9))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-google-genai-live: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-google-genai-live-v0.1.0...traceai-google-genai-live-v0.1.1) (2027-01-01)


### Bug Fixes

* **google-genai-live:** trace ordered context updates ([#370](https://github.com/future-agi/traceAI/issues/370)) ([9cd789c](https://github.com/future-agi/traceAI/commit/9cd789c66f05c0267a143f1af7afb61d3076904c))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-groq: 0.1.12</summary>

## [0.1.12](https://github.com/future-agi/traceAI/compare/traceai-groq-v0.1.11...traceai-groq-v0.1.12) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **groq:** a request that tracing cannot read still succeeds ([e2f7735](https://github.com/future-agi/traceAI/commit/e2f77354291a4ab922be02cf802b92bac104d3f3))
* **groq:** preserve streaming SDK lifecycle ([#387](https://github.com/future-agi/traceAI/issues/387)) ([9178353](https://github.com/future-agi/traceAI/commit/91783537ba4d52fe01d7f5fbbfc6ee7079d0e3c1))
* **groq:** set the provider name on chat completion spans ([5d4059e](https://github.com/future-agi/traceAI/commit/5d4059e4a9c5eccdad5a5fbc555e633c9081e156))
* **groq:** set the provider name on chat completion spans ([5e57c29](https://github.com/future-agi/traceAI/commit/5e57c2976574eccc449a0120c3be93cc6c1e26f1))
* **python:** end the span of a stream that the program drops ([d69cc06](https://github.com/future-agi/traceAI/commit/d69cc06d06ad8c523d7815ad48fc62706ba04469))
* **python:** end the span of a stream that the program drops ([e037b90](https://github.com/future-agi/traceAI/commit/e037b90efe53c2d0464bbe25f6e14b247ce042ee))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
</details>

<details><summary>traceai-guardrails: 0.2.3</summary>

## [0.2.3](https://github.com/future-agi/traceAI/compare/traceai-guardrails-v0.2.2...traceai-guardrails-v0.2.3) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** five integrations need fi-instrumentation-otel 1.5.3 or later ([ff6fc34](https://github.com/future-agi/traceAI/commit/ff6fc34fbc997f55264377e7a7c348bd98e24512))
</details>

<details><summary>traceai-haystack: 0.1.12</summary>

## [0.1.12](https://github.com/future-agi/traceAI/compare/traceai-haystack-v0.1.11...traceai-haystack-v0.1.12) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* fix typos in Python examples ([#945](https://github.com/future-agi/traceAI/issues/945)) ([dbcb38a](https://github.com/future-agi/traceAI/commit/dbcb38a0558ca59bbb7ca6e927b1bfdbb5ee34cf))
* **python:** name the Haystack calls that are recorded ([9b4189b](https://github.com/future-agi/traceAI/commit/9b4189bc1bde9d7d1d4215419d665fd66c6b6559))
* **python:** use one instrumentor per model call ([de8a453](https://github.com/future-agi/traceAI/commit/de8a45315ed295843f2f0d2b03a140d990f49e3e))
* **python:** use one instrumentor per model call ([853cc87](https://github.com/future-agi/traceAI/commit/853cc876985dfe3844954b64abdb7542ff9c95a6))
</details>

<details><summary>traceai-hermes-agent: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-hermes-agent-v0.1.1...traceai-hermes-agent-v0.1.2) (2027-01-01)


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** read switches like the other SDKs ([329322d](https://github.com/future-agi/traceAI/commit/329322dbb4ffc21de8b7f43f2b183f852cbfc444))
* **agent-core:** read switches like the other SDKs ([c9ed7b7](https://github.com/future-agi/traceAI/commit/c9ed7b7b5ae389a7b214289fd30f5d112dc80b8a))
* **agent-core:** treat a group as private only when no other account uses it ([4d123ac](https://github.com/future-agi/traceAI/commit/4d123acdc80f4d244649113f848f0948bf4467c1))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** accept project names in any script ([85be085](https://github.com/future-agi/traceAI/commit/85be085a93babb346cff539b0f4a501932bdf0ce))
* **coding-agents:** accept project names in any script ([78e1121](https://github.com/future-agi/traceAI/commit/78e1121392160ba7e48105dff431c00217fa5c01))
* **coding-agents:** keep content opt-outs when a setting is empty ([b989ea9](https://github.com/future-agi/traceAI/commit/b989ea9fb7e5d44bbb69298dac5d2bc1a12355d2))
* **coding-agents:** read the group of a login from the files of this machine in Python too ([b518dd8](https://github.com/future-agi/traceAI/commit/b518dd810935ed65c82cbfd76acfc4794b03adab))
* **hermes-agent:** apply the text rules of the other coding agents ([a3d250b](https://github.com/future-agi/traceAI/commit/a3d250bd035c55cc5add1b6197d2922577420d75))
* **hermes-agent:** apply the text rules of the other coding agents ([79b8536](https://github.com/future-agi/traceAI/commit/79b8536cef9db52c73c992e5e035cdd2e2b85c77))
* **hermes-agent:** hide private keys and names that start with an underscore ([59ef3b6](https://github.com/future-agi/traceAI/commit/59ef3b69b67c64fc350bf7d836f95c3d4a871239))
* **hermes-agent:** import on systems without Unix account modules ([30e4b2a](https://github.com/future-agi/traceAI/commit/30e4b2affc471711ac76099dc8c72a31345974ee))
* **hermes-agent:** load the installed plugin on Hermes 0.19 ([fee076e](https://github.com/future-agi/traceAI/commit/fee076ef855de60ebb8f4b63854e224b159ce1a6))
* **hermes-agent:** load the installed plugin on Hermes 0.19 ([bd91bf1](https://github.com/future-agi/traceAI/commit/bd91bf10be895b9be28749c62d15606d367545ac))
</details>

<details><summary>traceai-huggingface: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-huggingface-v0.1.2...traceai-huggingface-v0.1.3) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **huggingface:** record the text of a stream as its output ([a00e533](https://github.com/future-agi/traceAI/commit/a00e533a34242adf12028fc91da85020387ea7ed))
* **huggingface:** trace streams through completion and cancellation ([#887](https://github.com/future-agi/traceAI/issues/887)) ([4310eee](https://github.com/future-agi/traceAI/commit/4310eeedfa9e094285347b2c4c4c8e5f4f5774cd))
* **instrumentors:** apply hide settings to provider-specific attributes ([eb01bb0](https://github.com/future-agi/traceAI/commit/eb01bb029137ec4a12de39d695b5a8592d2cefa2))
* **instrumentors:** apply hide settings to provider-specific attributes ([a54447f](https://github.com/future-agi/traceAI/commit/a54447f19347f45024ed7d094f3f6597d774baef))
* **python:** Hugging Face stream text, Ollama second await, Bedrock guardrail status ([365d619](https://github.com/future-agi/traceAI/commit/365d619f6949438c202247708ee05b7ef6ecf133))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
</details>

<details><summary>traceai-lancedb: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-lancedb-v0.1.2...traceai-lancedb-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))
</details>

<details><summary>traceai-langchain: 0.2.5</summary>

## [0.2.5](https://github.com/future-agi/traceAI/compare/traceai-langchain-v0.2.4...traceai-langchain-v0.2.5) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* **anthropic,langchain:** nest AsyncMessages under LangChain, serialize messages to JSON, and propagate tool errors ([#856](https://github.com/future-agi/traceAI/issues/856)) ([44956f0](https://github.com/future-agi/traceAI/commit/44956f002f1fab4bd06e163cfdbed17bd066e3ef))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **langchain,openai-agents:** a run that recovers from an error ends with OK ([9845a5b](https://github.com/future-agi/traceAI/commit/9845a5b907178b1b48ffa38cb33535cbf6f93c90))
* **langchain,openai-agents:** a run that recovers from an error ends with OK ([807a265](https://github.com/future-agi/traceAI/commit/807a265a90d11431aced23d3517aa6bbb41f52cf))
* **langchain:** keep metadata set with using_metadata on every span ([f140634](https://github.com/future-agi/traceAI/commit/f1406345037f91acab492ab09932c69edf800d25))
* **langchain:** keep metadata set with using_metadata on every span ([300b160](https://github.com/future-agi/traceAI/commit/300b16038cdefdd212212b0893e7fa3f01a78269))
* **langchain:** keep the run's metadata next to other context values ([2e0974a](https://github.com/future-agi/traceAI/commit/2e0974aed771880c08853852bf471e582eaa0ff0))
* **langchain:** read only the values that an object holds ([65771db](https://github.com/future-agi/traceAI/commit/65771db42887ef29479333d5c3f207202a418f1a))
* **langchain:** record objects of the application with their text ([c63fad4](https://github.com/future-agi/traceAI/commit/c63fad4aed34daf696d9e68c403178306f813bfd))
* **langchain:** record objects of the application with their text ([7504245](https://github.com/future-agi/traceAI/commit/7504245ad4dcf728e3e3b28565f6c480bc13246e))
* **langchain:** record text and number classes with their own text ([469bd56](https://github.com/future-agi/traceAI/commit/469bd567f67540faa04d84b8f84e91deb9387000))
* **langchain:** record the other values next to one that cannot be read ([718df06](https://github.com/future-agi/traceAI/commit/718df06c93dd0883d82f3337a06600e7f1543988))
* **langchain:** record the other values next to one that cannot be read ([10fd2c2](https://github.com/future-agi/traceAI/commit/10fd2c27bc904150272ec546d23e8dff6ad1a75c))
* **langchain:** write only the type of a key that is a tuple or an object ([de98630](https://github.com/future-agi/traceAI/commit/de986305408c3a55c8da9f1a498ae1e7fbe05698))
* **otel:** improve 401/403 export error logging and harden FI_TRACES_URL handling ([#869](https://github.com/future-agi/traceAI/issues/869)) ([dc01af5](https://github.com/future-agi/traceAI/commit/dc01af5c62d1fddc7cc8b61c763b12d6b700884f))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
* **python:** use one instrumentor per model call ([de8a453](https://github.com/future-agi/traceAI/commit/de8a45315ed295843f2f0d2b03a140d990f49e3e))
* **python:** use one instrumentor per model call ([853cc87](https://github.com/future-agi/traceAI/commit/853cc876985dfe3844954b64abdb7542ff9c95a6))
* say which calls the framework packages record ([324b97e](https://github.com/future-agi/traceAI/commit/324b97ebfe14b89b1bec144dd8bcef27a5ba2f02))
</details>

<details><summary>traceai-litellm: 0.1.13</summary>

## [0.1.13](https://github.com/future-agi/traceAI/compare/traceai-litellm-v0.1.12...traceai-litellm-v0.1.13) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **litellm:** keep the reply, model and input of large embedding batches ([c143e61](https://github.com/future-agi/traceAI/commit/c143e617bca41d962848ba5201a9db8d896e5456))
* **litellm:** one span for a request to an own provider class ([fe6715b](https://github.com/future-agi/traceAI/commit/fe6715b9af19d1bb9b117904a296a912d51242a9))
* **litellm:** preserve request context and streaming lifecycle (lands [#246](https://github.com/future-agi/traceAI/issues/246) with QA fixes) ([#886](https://github.com/future-agi/traceAI/issues/886)) ([39ecf5a](https://github.com/future-agi/traceAI/commit/39ecf5a9b44bc7e35cd901854eca50a212e95ba6))
* **litellm:** put the error message in the status of a failed call ([3b8ecdc](https://github.com/future-agi/traceAI/commit/3b8ecdc21399f857dc0c92fcca870beecdc9a7d6))
* **litellm:** put the error message in the status of a failed call ([283015f](https://github.com/future-agi/traceAI/commit/283015fb9b5032b4a57f9debf022ab6deb25021c))
* **litellm:** record callbacks of async calls with threading instrumentation ([94c765e](https://github.com/future-agi/traceAI/commit/94c765e6afeaa267daa9b3c31ef02b660a67f67b))
* **litellm:** record calls without a Python caller and requests through a Router ([6bf7670](https://github.com/future-agi/traceAI/commit/6bf767045dda53fa05ec5898b81816a50a0f1bc3))
* **litellm:** record messages with any role and all their fields ([a8fae7d](https://github.com/future-agi/traceAI/commit/a8fae7d7c8cfbe99886fa42834216d02745e159f))
* **litellm:** record messages, answers and embeddings in readable fields ([85b8b83](https://github.com/future-agi/traceAI/commit/85b8b83dad39fb02090241a8fafbd45c29f59588))
* **litellm:** record messages, answers and embeddings in readable fields ([e4cc51a](https://github.com/future-agi/traceAI/commit/e4cc51a2f54017378dcff241178e521e17e9275d))
* **litellm:** record model requests of callbacks that start during a call ([e4700c7](https://github.com/future-agi/traceAI/commit/e4700c709d7ef5c314103183fb44f6ce8726605a))
* **litellm:** record the model requests of callbacks and own provider classes ([ada7f29](https://github.com/future-agi/traceAI/commit/ada7f297790dbaff1a81e608cd4eef4b56b46931))
* **litellm:** record the text of a response as its output ([1222cd0](https://github.com/future-agi/traceAI/commit/1222cd089e4259bba6b728dfb5c0b6649bf3e0fc))
* **litellm:** use one rule for content parts with every core version ([0935d8d](https://github.com/future-agi/traceAI/commit/0935d8d132b2c49c11983f767e4c8467b29a6410))
* **privacy:** hide audio parts of chat input with the input settings ([9395fff](https://github.com/future-agi/traceAI/commit/9395fff7a869b7bbabe65de58e801053677d2994))
* **privacy:** hide audio parts of chat input with the input settings ([0e9b7a1](https://github.com/future-agi/traceAI/commit/0e9b7a194659e1be61fe2fb07895e928622ffed8))
* Python install names and LiteLLM version selectors ([#701](https://github.com/future-agi/traceAI/issues/701)) ([8cdc109](https://github.com/future-agi/traceAI/commit/8cdc10995200f0d90bb10f28e40e204d5da3e92d))
* **python:** accept older versions of instructor and OpenTelemetry ([aa37fd6](https://github.com/future-agi/traceAI/commit/aa37fd6c3d71f900d366060f5fad2b3efcc88d8d))
* **python:** accept older versions of instructor and OpenTelemetry ([47247f6](https://github.com/future-agi/traceAI/commit/47247f6723450b68ef64585efbfabe816a4871a6))
* **python:** leave other tracing on during LiteLLM, Portkey and Redis calls ([744ad62](https://github.com/future-agi/traceAI/commit/744ad62567eb5d5136840509297e605fb45a99b6))
* **python:** leave other tracing on during LiteLLM, Portkey and Redis calls ([fac9ffa](https://github.com/future-agi/traceAI/commit/fac9ffaf060e40d3e420f8517d742cc8297658cc))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))


### Performance Improvements

* **litellm:** redact each text of a conversation once ([0c995ec](https://github.com/future-agi/traceAI/commit/0c995ecbb86a49ae7a7d794acb4a6286d16de272))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* correct two change logs for the next version ([43af8c2](https://github.com/future-agi/traceAI/commit/43af8c245635680ef5aa66ab05cb3cdae05e5e0f))
* **litellm:** say which form input.value has in the next version ([1b5911d](https://github.com/future-agi/traceAI/commit/1b5911d74d1e4e214913be5fed224a1d58216086))
</details>

<details><summary>traceai-livekit: 0.2.2</summary>

## [0.2.2](https://github.com/future-agi/traceAI/compare/traceai-livekit-v0.2.1...traceai-livekit-v0.2.2) (2027-01-01)


### Features

* **livekit:** record committed conversation turns on the call root ([7181caa](https://github.com/future-agi/traceAI/commit/7181caa6d5a0bfce9f4d817642e51460218c80a8))
* **livekit:** record committed conversation turns on the call root ([4f8e29a](https://github.com/future-agi/traceAI/commit/4f8e29aa1a44049dc89214490e2b23392ccbc294))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **core:** read a known secret as a whole when a provider key is part of it ([1f794fa](https://github.com/future-agi/traceAI/commit/1f794fa32cd36074578b4698c4f1eb9c7a683b21))
* **instrumentation:** harden instrumentation batch ([#953](https://github.com/future-agi/traceAI/issues/953)) ([3fa8eda](https://github.com/future-agi/traceAI/commit/3fa8edae7e6c9e84c5484330c970c50ae4e6842f))
* **livekit:** apply the content settings to LiveKit spans ([20b15c6](https://github.com/future-agi/traceAI/commit/20b15c66a424dc46c8e569649500028cff9e8594))
* **livekit:** apply the content settings to LiveKit spans ([e7e8a12](https://github.com/future-agi/traceAI/commit/e7e8a12d6e3ea7fd2a6975195c0f0d2709f680cd))
* **livekit:** apply the settings from register() and init() everywhere ([a60c9e0](https://github.com/future-agi/traceAI/commit/a60c9e03b171f89adcdd8df3d2653c9f650f730d))
* **livekit:** honor every applicable hide policy and the span value limit ([f78f2a5](https://github.com/future-agi/traceAI/commit/f78f2a564688a3e68bf107e0bf0b1de3cabbe7f0))
* **livekit:** import the transcript policy from its module ([4f04ea8](https://github.com/future-agi/traceAI/commit/4f04ea867338aaadf0288dadd171bd383d8f1f67))
* **livekit:** keep text and measurements readable under the content settings ([57643a8](https://github.com/future-agi/traceAI/commit/57643a8a81771f54277c5fdd97a6ef1fd0694718))
* **livekit:** keep the caller's number in LiveKit's own attribute ([94f78c4](https://github.com/future-agi/traceAI/commit/94f78c4d2c4ed5f9f02a18ddc372384032afe399))
* **livekit:** keep the caller's number in LiveKit's own attribute ([d4ae23f](https://github.com/future-agi/traceAI/commit/d4ae23f043452a5a43163fa1a16b7b9ffbc83e67))
* **livekit:** read the value-length limit from the span's attributes ([307bbdb](https://github.com/future-agi/traceAI/commit/307bbdb88155e2dfe012d7b4adb45ec1f8a7dc68))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
</details>

<details><summary>traceai-llamaindex: 0.1.13</summary>

## [0.1.13](https://github.com/future-agi/traceAI/compare/traceai-llamaindex-v0.1.12...traceai-llamaindex-v0.1.13) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **llamaindex:** use model_dump_json on Pydantic v2 models to avoid deprecation warnings ([#897](https://github.com/future-agi/traceAI/issues/897)) ([3ace98e](https://github.com/future-agi/traceAI/commit/3ace98efb8220dc5e8e201584fd7838065e1569e))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* **traceai-llamaindex:** keep the answer of a folded stream and the kind of async streams ([c351a2a](https://github.com/future-agi/traceAI/commit/c351a2ac9c9d91186e254b970f70aa3d5f2b54ac))
* **traceai:** harden secret redaction parity, oversized attribute handling, Open WebUI 0.14, Vitest 5, and packaging ([#864](https://github.com/future-agi/traceAI/issues/864)) ([8876395](https://github.com/future-agi/traceAI/commit/88763954c7579d67243b0b4cb72ff2833d1730f5))


### Documentation

* fix typos in Python examples ([#945](https://github.com/future-agi/traceAI/issues/945)) ([dbcb38a](https://github.com/future-agi/traceAI/commit/dbcb38a0558ca59bbb7ca6e927b1bfdbb5ee34cf))
</details>

<details><summary>traceai-mcp: 0.1.5</summary>

## [0.1.5](https://github.com/future-agi/traceAI/compare/traceai-mcp-v0.1.4...traceai-mcp-v0.1.5) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))


### Documentation

* say which settings uploads follow ([8685397](https://github.com/future-agi/traceAI/commit/8685397404f78b89dfbc762d5f91281bffdca0ce))
</details>

<details><summary>traceai-mcp-use: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-mcp-use-v0.1.1...traceai-mcp-use-v0.1.2) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
* say which settings uploads follow ([8685397](https://github.com/future-agi/traceAI/commit/8685397404f78b89dfbc762d5f91281bffdca0ce))
</details>

<details><summary>traceai-milvus: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-milvus-v0.1.2...traceai-milvus-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-minimax: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-minimax-v0.1.2...traceai-minimax-v0.1.3) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **minimax,xai,deepseek:** export dropped streams and leave every call as it is ([0c00570](https://github.com/future-agi/traceAI/commit/0c00570d66c58aab7236e8ed0b25e73e65bb6cf4))
* **minimax,xai,deepseek:** keep the SDK stream interface and record cancelled calls ([52702cf](https://github.com/future-agi/traceAI/commit/52702cf01f695a74b6b491a9b586f4845ca9bf32))
* **minimax,xai,deepseek:** keep the SDK stream interface and record cancelled calls ([049312b](https://github.com/future-agi/traceAI/commit/049312b4931cc942d85c923e844545f8adb2165e))
* **minimax,xai:** let close() work with the first openai 1.x streams ([8acc055](https://github.com/future-agi/traceAI/commit/8acc0559db912cf6ccccd28ce2bc5549bcc5c26e))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-mistralai: 0.1.12</summary>

## [0.1.12](https://github.com/future-agi/traceAI/compare/traceai-mistralai-v0.1.11...traceai-mistralai-v0.1.12) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
</details>

<details><summary>traceai-mongodb: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-mongodb-v0.1.2...traceai-mongodb-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
* **vector stores:** read the provider's settings when a span starts ([cf97237](https://github.com/future-agi/traceAI/commit/cf97237eee20df4ec9fade7535a5a282ef85f888))
* **vector-stores:** apply the privacy settings to context attributes ([bb81023](https://github.com/future-agi/traceAI/commit/bb810230e971186082b322469527353994fbaf52))
* **vector-stores:** keep Python 3.9 working ([9de66bc](https://github.com/future-agi/traceAI/commit/9de66bca51b5b5246d396b4350cf56a4e86b9732))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-ollama: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-ollama-v0.1.2...traceai-ollama-v0.1.3) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **ollama:** accept another await of an async stream ([c521c5c](https://github.com/future-agi/traceAI/commit/c521c5c60834eae3949eac7bdadab0bb010c6217))
* **ollama:** preserve native Python streaming contracts ([#426](https://github.com/future-agi/traceAI/issues/426)) ([a90669e](https://github.com/future-agi/traceAI/commit/a90669e39f943f047f3f2957b6f0d900c08e8480))
* **python:** Hugging Face stream text, Ollama second await, Bedrock guardrail status ([365d619](https://github.com/future-agi/traceAI/commit/365d619f6949438c202247708ee05b7ef6ecf133))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-openai: 0.1.17</summary>

## [0.1.17](https://github.com/future-agi/traceAI/compare/traceai-openai-v0.1.16...traceai-openai-v0.1.17) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **cerebras:** complete native Python tracing contracts ([#361](https://github.com/future-agi/traceAI/issues/361)) ([60e690b](https://github.com/future-agi/traceAI/commit/60e690ba8ab8098d446881a8558972c560545d7d))
* **cerebras:** complete native Python tracing contracts ([#361](https://github.com/future-agi/traceAI/issues/361)) ([3aedc77](https://github.com/future-agi/traceAI/commit/3aedc777297ffdad360f18b96b0bfe10f139c738))
* **openai:** attribute BytePlus ModelArk and Cloudflare unified routes ([#878](https://github.com/future-agi/traceAI/issues/878)) ([de63943](https://github.com/future-agi/traceAI/commit/de6394340fdb15b4ac2fec363f8f66b0dd193077))
* **openai:** attribute MiniMax requests to their provider ([#406](https://github.com/future-agi/traceAI/issues/406)) ([5344861](https://github.com/future-agi/traceAI/commit/5344861ae726787ec7df903c95baed9a490a4355))
* **openai:** attribute Qwen Hong Kong requests to DashScope ([#498](https://github.com/future-agi/traceAI/issues/498)) ([9dfec52](https://github.com/future-agi/traceAI/commit/9dfec526d09b1dbec5a1db0f28bbaeca431a1d1b))
* **openai:** capture Perplexity Responses extensions ([#437](https://github.com/future-agi/traceAI/issues/437)) ([7ed3048](https://github.com/future-agi/traceAI/commit/7ed304890bb71bd22eeef744c8d426e5a99040f7))
* **openai:** capture transcription usage and stream lifecycle ([#411](https://github.com/future-agi/traceAI/issues/411)) ([400f0bd](https://github.com/future-agi/traceAI/commit/400f0bd2c6b2f133f779049f5230c2e1d50c225a))
* **openai:** let a retried close finish in the cancelled-close stream test ([4dd1119](https://github.com/future-agi/traceAI/commit/4dd11199c0f9779c159c57f486edf3f9e5b6d0e3))
* **openai:** preserve active exception on stream close for openai 3.73+ ([#919](https://github.com/future-agi/traceAI/issues/919)) ([e23ac90](https://github.com/future-agi/traceAI/commit/e23ac90918dc00ef98ce3a87fcba33cfe4032582))
* **openai:** record only known settings from the extra_body of a Responses call ([7e0e8f5](https://github.com/future-agi/traceAI/commit/7e0e8f5bff1e85c4da188c2b45f9ef930cf8e9e8))
* **openai:** record only known settings from the extra_body of a Responses call ([d141326](https://github.com/future-agi/traceAI/commit/d14132616c120d6da5c7ec0f5465cd428a1d5bda))
* **openai:** stop the provider workflows hanging on a retried stream close ([ac26665](https://github.com/future-agi/traceAI/commit/ac2666557dc78d128390a99fabe62897ad6f88bf))
* **otel:** improve 401/403 export error logging and harden FI_TRACES_URL handling ([#869](https://github.com/future-agi/traceAI/issues/869)) ([dc01af5](https://github.com/future-agi/traceAI/commit/dc01af5c62d1fddc7cc8b61c763b12d6b700884f))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
* **openai:** say which recorded field is the earlier name of another ([c69cc97](https://github.com/future-agi/traceAI/commit/c69cc97d98c2d83c3b78e32ed4351374d93f17ee))
</details>

<details><summary>traceai-openai-agents: 0.1.9</summary>

## [0.1.9](https://github.com/future-agi/traceAI/compare/traceai-openai-agents-v0.1.8...traceai-openai-agents-v0.1.9) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **langchain,openai-agents:** a run that recovers from an error ends with OK ([9845a5b](https://github.com/future-agi/traceAI/commit/9845a5b907178b1b48ffa38cb33535cbf6f93c90))
* **langchain,openai-agents:** a run that recovers from an error ends with OK ([807a265](https://github.com/future-agi/traceAI/commit/807a265a90d11431aced23d3517aa6bbb41f52cf))
* **openai-agents:** hide custom span data with every core version ([cdfc74c](https://github.com/future-agi/traceAI/commit/cdfc74c9b007f76d8d9155f33339afe5d40cf525))
* **openai-agents:** hide the data of a custom span with the input and output settings ([2b4d91c](https://github.com/future-agi/traceAI/commit/2b4d91c03ef01d7002e11fa60dde6fa9cb4930b4))
* **openai-agents:** hide the data of a custom span with the input and output settings ([974bc33](https://github.com/future-agi/traceAI/commit/974bc331bee8fef2d17403705fd97a9e5650abdc))
* **openai-agents:** only a later agent or model call ends an earlier error ([7ccfe8d](https://github.com/future-agi/traceAI/commit/7ccfe8d83e68acfd94508c72e7ccb0db5329038b))
* **openai-agents:** preserve completed Python tracing data ([#429](https://github.com/future-agi/traceAI/issues/429)) ([07b1931](https://github.com/future-agi/traceAI/commit/07b1931bfef15a31f72e453796b0d8cc606b9e38))
* **openai-agents:** read the settings given to register for custom spans ([91e7a86](https://github.com/future-agi/traceAI/commit/91e7a869418819f11ec9d4cfb766119248072ae9))
* **openai-agents:** stop tracing on uninstrument ([50686fc](https://github.com/future-agi/traceAI/commit/50686fc505b6185e6b01a38ec8ec6237ed613115))
* **openai-agents:** stop tracing on uninstrument ([aea1b9d](https://github.com/future-agi/traceAI/commit/aea1b9d3136d02f29521db80121ea0bc74006480))
* **openai-agents:** work left over from an ended run keeps its error ([7858873](https://github.com/future-agi/traceAI/commit/78588734f04a205fd532a58b961b1036943b252e))
* **traceai:** harden secret redaction parity, oversized attribute handling, Open WebUI 0.14, Vitest 5, and packaging ([#864](https://github.com/future-agi/traceAI/issues/864)) ([8876395](https://github.com/future-agi/traceAI/commit/88763954c7579d67243b0b4cb72ff2833d1730f5))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* say which settings uploads follow ([8685397](https://github.com/future-agi/traceAI/commit/8685397404f78b89dfbc762d5f91281bffdca0ce))
</details>

<details><summary>traceai-openai-realtime: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-openai-realtime-v0.1.0...traceai-openai-realtime-v0.1.1) (2027-01-01)


### Bug Fixes

* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
</details>

<details><summary>traceai-pgvector: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-pgvector-v0.1.1...traceai-pgvector-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **pgvector:** one span for each vector command, next to other instrumentation ([b01709e](https://github.com/future-agi/traceAI/commit/b01709e21da26926cefef43fda39384a1e691e3c))
* **pgvector:** one span for each vector command, next to other instrumentation ([6a25824](https://github.com/future-agi/traceAI/commit/6a25824f2f9efcca76ddf1a7038372780cbd9d00))
* **pgvector:** restore Python tracing with maintained drivers ([#439](https://github.com/future-agi/traceAI/issues/439)) ([2a9ce58](https://github.com/future-agi/traceAI/commit/2a9ce58b9ee3dea25b0a4114f62860745ab26c2a))
* **pgvector:** run the command when the settings of a span fail ([b7a5a7e](https://github.com/future-agi/traceAI/commit/b7a5a7e34be71776869527f9a315708750c56ebc))
* **pgvector:** set the status of a failed command once ([ea89476](https://github.com/future-agi/traceAI/commit/ea89476c6f1196c95d44156c5092ad655369a254))
* **python:** accept older versions of instructor and OpenTelemetry ([aa37fd6](https://github.com/future-agi/traceAI/commit/aa37fd6c3d71f900d366060f5fad2b3efcc88d8d))
* **python:** accept older versions of instructor and OpenTelemetry ([47247f6](https://github.com/future-agi/traceAI/commit/47247f6723450b68ef64585efbfabe816a4871a6))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
* **vector stores:** read the provider's settings when a span starts ([cf97237](https://github.com/future-agi/traceAI/commit/cf97237eee20df4ec9fade7535a5a282ef85f888))
* **vector-stores:** apply the privacy settings to context attributes ([bb81023](https://github.com/future-agi/traceAI/commit/bb810230e971186082b322469527353994fbaf52))
* **vector-stores:** keep Python 3.9 working ([9de66bc](https://github.com/future-agi/traceAI/commit/9de66bca51b5b5246d396b4350cf56a4e86b9732))
</details>

<details><summary>traceai-pinecone: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-pinecone-v0.1.1...traceai-pinecone-v0.1.2) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **instrumentors:** apply hide settings to provider-specific attributes ([eb01bb0](https://github.com/future-agi/traceAI/commit/eb01bb029137ec4a12de39d695b5a8592d2cefa2))
* **instrumentors:** apply hide settings to provider-specific attributes ([a54447f](https://github.com/future-agi/traceAI/commit/a54447f19347f45024ed7d094f3f6597d774baef))
* **pinecone:** trace async REST and gRPC vector operations ([#925](https://github.com/future-agi/traceAI/issues/925)) ([2140a94](https://github.com/future-agi/traceAI/commit/2140a94aa9bf82773666afe7beca1e1de0d4c982))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-pipecat: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/traceai-pipecat-v0.1.3...traceai-pipecat-v0.1.4) (2027-01-01)


### Features

* **pipecat:** record committed conversation turns on the conversation span ([6dcb852](https://github.com/future-agi/traceAI/commit/6dcb8523b7239e45c8b1ca16114ff48c106e4589))
* **pipecat:** record committed conversation turns on the conversation span ([0aa3ec3](https://github.com/future-agi/traceAI/commit/0aa3ec3df6d3cad77ce2fa057ee5452193409573))
* **privacy:** apply the hide settings to spans that libraries write themselves ([8df7378](https://github.com/future-agi/traceAI/commit/8df7378934da8992c1bda7909da8deecb9701802))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **pipecat:** enforce native span privacy policy and authenticate OTel GenAI fixtures ([#949](https://github.com/future-agi/traceAI/issues/949)) ([cdc8285](https://github.com/future-agi/traceAI/commit/cdc82851edea1fbd0922668518b4dc1ed680cce7))
* **pipecat:** import the transcript policy from its module ([bd51433](https://github.com/future-agi/traceAI/commit/bd51433bb3b96cf3d0da7beac7a3c4bdc8be4bf8))
* **pipecat:** preserve configured exporters during native span mapping ([#434](https://github.com/future-agi/traceAI/issues/434)) ([3272bc0](https://github.com/future-agi/traceAI/commit/3272bc01809c3dff5ec3be0314297de91a6866ee))
* **pipecat:** tighten when the conversation transcript is written ([d0ea1f8](https://github.com/future-agi/traceAI/commit/d0ea1f86d81765ec67ad720e13b6166d26da1e0f))
* **pipecat:** tighten when the conversation transcript is written ([85ae43e](https://github.com/future-agi/traceAI/commit/85ae43e900b37108007b0480ea63d250f2aa9bc6))
* Python install names and LiteLLM version selectors ([#701](https://github.com/future-agi/traceAI/issues/701)) ([8cdc109](https://github.com/future-agi/traceAI/commit/8cdc10995200f0d90bb10f28e40e204d5da3e92d))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* **pipecat:** name the hide settings that apply to exported spans ([5ce6685](https://github.com/future-agi/traceAI/commit/5ce668566c488d4a2efd3e99400b02edd4ecf82f))
* **pipecat:** name the hide settings that apply to exported spans ([f5c4dce](https://github.com/future-agi/traceAI/commit/f5c4dced0be190253c7c4109472fe0eb4a55866b))
* **pipecat:** name what stays with all hide settings on ([764873b](https://github.com/future-agi/traceAI/commit/764873bafe75cf3a8dd20273076c5fde5f8216de))
* **pipecat:** say in the exporter that the hide settings remove content ([5531213](https://github.com/future-agi/traceAI/commit/5531213894b5dde7e54becd143274236ba67309a))
* **pipecat:** say what each hide setting covers and what stays ([3d367fd](https://github.com/future-agi/traceAI/commit/3d367fd8330c8b42642c76a0b3d4d31de11e3d6e))
* say which packages and versions the hide settings were tested with ([ceb5710](https://github.com/future-agi/traceAI/commit/ceb5710b4b66b71807a844479704ce0fb88a9e31))
</details>

<details><summary>traceai-portkey: 0.1.5</summary>

## [0.1.5](https://github.com/future-agi/traceAI/compare/traceai-portkey-v0.1.4...traceai-portkey-v0.1.5) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* **bedrock,portkey,vertexai:** record the request fields of agent, gateway and raw calls ([5e265d2](https://github.com/future-agi/traceAI/commit/5e265d2003c2fe08f3d8038dd42b64b8df0ce64c))
* **bedrock,portkey:** record members whose names only look like credentials ([6fd2bca](https://github.com/future-agi/traceAI/commit/6fd2bcabfa450c4ca1abf2f497348ee8c1a00f58))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **litellm:** record callbacks of async calls with threading instrumentation ([94c765e](https://github.com/future-agi/traceAI/commit/94c765e6afeaa267daa9b3c31ef02b660a67f67b))
* **litellm:** record model requests of callbacks that start during a call ([e4700c7](https://github.com/future-agi/traceAI/commit/e4700c709d7ef5c314103183fb44f6ce8726605a))
* **portkey:** record every parameter the caller sets ([5457823](https://github.com/future-agi/traceAI/commit/5457823ec1526b73f75b654e45c1f71371db4144))
* **portkey:** record sync, cursor, input and output tokens ([e62e019](https://github.com/future-agi/traceAI/commit/e62e019d60007b7cb1d740acb21cab507661b078))
* **portkey:** trace async calls and full streaming lifecycles ([#432](https://github.com/future-agi/traceAI/issues/432)) ([e230405](https://github.com/future-agi/traceAI/commit/e2304056433b7fb22dd01f0113c3198d11074446))
* **python:** accept older versions of instructor and OpenTelemetry ([aa37fd6](https://github.com/future-agi/traceAI/commit/aa37fd6c3d71f900d366060f5fad2b3efcc88d8d))
* **python:** accept older versions of instructor and OpenTelemetry ([47247f6](https://github.com/future-agi/traceAI/commit/47247f6723450b68ef64585efbfabe816a4871a6))
* **python:** end the span of a stream that the program drops ([d69cc06](https://github.com/future-agi/traceAI/commit/d69cc06d06ad8c523d7815ad48fc62706ba04469))
* **python:** end the span of a stream that the program drops ([e037b90](https://github.com/future-agi/traceAI/commit/e037b90efe53c2d0464bbe25f6e14b247ce042ee))
* **python:** leave other tracing on during LiteLLM, Portkey and Redis calls ([744ad62](https://github.com/future-agi/traceAI/commit/744ad62567eb5d5136840509297e605fb45a99b6))
* **python:** leave other tracing on during LiteLLM, Portkey and Redis calls ([fac9ffa](https://github.com/future-agi/traceAI/commit/fac9ffaf060e40d3e420f8517d742cc8297658cc))
* **vertexai,portkey:** record the whole prediction request and list position tokens ([9aec36f](https://github.com/future-agi/traceAI/commit/9aec36fbc0709d1ca7916def8c58384bbd3a42e3))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
</details>

<details><summary>traceai-pydantic-ai: 0.2.1</summary>

## [0.2.1](https://github.com/future-agi/traceAI/compare/traceai-pydantic-ai-v0.2.0...traceai-pydantic-ai-v0.2.1) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **pydantic-ai:** count each request of an iter() run once ([b07076e](https://github.com/future-agi/traceAI/commit/b07076e0cc102b7e8175e6196919870d0a375a90))
* **pydantic-ai:** keep iter() independent of its recording ([be246d8](https://github.com/future-agi/traceAI/commit/be246d8916fc373993b7b405cbfb5cd22c519fb0))
* **pydantic-ai:** keep the inferred agent name ([863866f](https://github.com/future-agi/traceAI/commit/863866feceb7d6debe6d0414dd10514bfba327ae))
* **pydantic-ai:** keep the inferred agent name ([ed47d9a](https://github.com/future-agi/traceAI/commit/ed47d9a14a15f57cd35f0dd056c9ed4ab61f5988))
* **pydantic-ai:** record an output function by its name ([15e38bc](https://github.com/future-agi/traceAI/commit/15e38bc4d0c11f688f3a2d165df39a5ec1bc5a23))
* **pydantic-ai:** record the instructions as the agent was given them ([469adbb](https://github.com/future-agi/traceAI/commit/469adbb88c5a619132dc20d2d4083a63d52c878e))
* **pydantic-ai:** record the instructions as the agent was given them ([4dc2ced](https://github.com/future-agi/traceAI/commit/4dc2cedf03eaff95c1cea53cddad7dea71217f0d))
* **pydantic-ai:** record what a run records on streamed agent runs ([#699](https://github.com/future-agi/traceAI/issues/699)) ([e7dbe08](https://github.com/future-agi/traceAI/commit/e7dbe0883074bb8e36d3485eff7bd4706ed08e5a))
* **pydantic-ai:** remove LLM 2000-char truncation and use core message helpers (TH-16785) ([84f543c](https://github.com/future-agi/traceAI/commit/84f543c8f4391a001c89a489f46ebfde085c190a))
* **pydantic-ai:** set canonical span kind and I/O on child LLM and tool spans (TH-16785) ([3d65fe3](https://github.com/future-agi/traceAI/commit/3d65fe3b504acf9f387254bbb3a134daca558791))
* **pydantic-ai:** set span kind and I/O on child LLM and tool spans (TH-16785) ([057ea1d](https://github.com/future-agi/traceAI/commit/057ea1d27888a7d83cb964fee32915c85a60b2dd))
* **pydantic-ai:** trace Agent.iter() as one agent run ([9e10897](https://github.com/future-agi/traceAI/commit/9e108971c9af86a297db7a92ba33ef7ed8774c08))
* **pydantic-ai:** trace Agent.iter() as one agent run ([bbb6ba3](https://github.com/future-agi/traceAI/commit/bbb6ba3253c38a1f15cd53c678626677377aaa8b))
* **pydantic-ai:** trace installs that have only pydantic-ai-slim ([07abbb1](https://github.com/future-agi/traceAI/commit/07abbb1c8a7e511c1c9f77570c8070195ae5d6c3))
* **pydantic-ai:** trace installs that have only pydantic-ai-slim ([2cf5b1a](https://github.com/future-agi/traceAI/commit/2cf5b1ac1e6b0b07bfa48d1c78fceaff877cf451))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
* **pydantic-ai:** say what the two hide settings cover ([7e85306](https://github.com/future-agi/traceAI/commit/7e853064a9188ec62ed1555f7b8ccf7e4297a226))
* **python:** use one instrumentor per model call ([de8a453](https://github.com/future-agi/traceAI/commit/de8a45315ed295843f2f0d2b03a140d990f49e3e))
* **python:** use one instrumentor per model call ([853cc87](https://github.com/future-agi/traceAI/commit/853cc876985dfe3844954b64abdb7542ff9c95a6))
* say which calls the framework packages record ([324b97e](https://github.com/future-agi/traceAI/commit/324b97ebfe14b89b1bec144dd8bcef27a5ba2f02))
</details>

<details><summary>traceai-qdrant: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-qdrant-v0.1.1...traceai-qdrant-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))
* **qdrant:** trace Python async and batch queries ([#422](https://github.com/future-agi/traceAI/issues/422)) ([d37dd7d](https://github.com/future-agi/traceAI/commit/d37dd7df12f811d2271959b788f2285cc14e8ea4))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
* **vector stores:** read the provider's settings when a span starts ([cf97237](https://github.com/future-agi/traceAI/commit/cf97237eee20df4ec9fade7535a5a282ef85f888))
* **vector-stores:** apply the privacy settings to context attributes ([bb81023](https://github.com/future-agi/traceAI/commit/bb810230e971186082b322469527353994fbaf52))
* **vector-stores:** keep Python 3.9 working ([9de66bc](https://github.com/future-agi/traceAI/commit/9de66bca51b5b5246d396b4350cf56a4e86b9732))
</details>

<details><summary>traceai-redis: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-redis-v0.1.1...traceai-redis-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** accept older versions of instructor and OpenTelemetry ([aa37fd6](https://github.com/future-agi/traceAI/commit/aa37fd6c3d71f900d366060f5fad2b3efcc88d8d))
* **python:** accept older versions of instructor and OpenTelemetry ([47247f6](https://github.com/future-agi/traceAI/commit/47247f6723450b68ef64585efbfabe816a4871a6))
* **python:** leave other tracing on during LiteLLM, Portkey and Redis calls ([744ad62](https://github.com/future-agi/traceAI/commit/744ad62567eb5d5136840509297e605fb45a99b6))
* **python:** leave other tracing on during LiteLLM, Portkey and Redis calls ([fac9ffa](https://github.com/future-agi/traceAI/commit/fac9ffaf060e40d3e420f8517d742cc8297658cc))
* **python:** record filters, error names and tool text as before ([e40ea55](https://github.com/future-agi/traceAI/commit/e40ea55fbc77cefb83192b4438a50c9f383a39bd))
* **python:** record filters, error names and tool text as the published versions do ([311226c](https://github.com/future-agi/traceAI/commit/311226c5a85c9d9d9f24478949ffa1513ab454ae))
* **python:** set the span kind on vector store spans ([0e641f2](https://github.com/future-agi/traceAI/commit/0e641f24dc54bf00c23bc72a2260b3ead0e7ca24))
* **python:** set the span kind on vector store spans ([a38cdf8](https://github.com/future-agi/traceAI/commit/a38cdf860d7ab28c2576bc2872e6723f4c06357b))
* **redis:** preserve Python vector search behavior ([#454](https://github.com/future-agi/traceAI/issues/454)) ([ab7901b](https://github.com/future-agi/traceAI/commit/ab7901b54524b36a84fcf2b38b1940a066b538fb))
</details>

<details><summary>traceai-replicate: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-replicate-v0.1.0...traceai-replicate-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
</details>

<details><summary>traceai-semantic-kernel: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-semantic-kernel-v0.1.2...traceai-semantic-kernel-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** five integrations need fi-instrumentation-otel 1.5.3 or later ([ff6fc34](https://github.com/future-agi/traceAI/commit/ff6fc34fbc997f55264377e7a7c348bd98e24512))


### Documentation

* **python:** name the Haystack calls that are recorded ([9b4189b](https://github.com/future-agi/traceAI/commit/9b4189bc1bde9d7d1d4215419d665fd66c6b6559))
* **python:** use one instrumentor per model call ([853cc87](https://github.com/future-agi/traceAI/commit/853cc876985dfe3844954b64abdb7542ff9c95a6))
</details>

<details><summary>traceai-smolagents: 0.1.9</summary>

## [0.1.9](https://github.com/future-agi/traceAI/compare/traceai-smolagents-v0.1.8...traceai-smolagents-v0.1.9) (2027-01-01)


### Features

* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **smolagents:** apply the input settings to the task and additional_args ([16c2da0](https://github.com/future-agi/traceAI/commit/16c2da08e8d551a42227357cc447910d8e1de0b3))
* **smolagents:** count the tokens of a run once ([20a1972](https://github.com/future-agi/traceAI/commit/20a1972619778c21bb8fd55c9969d75f2d480afe))
* **smolagents:** count the tokens of a run once ([8c2ba16](https://github.com/future-agi/traceAI/commit/8c2ba16ef1da7cd733ca5d2f176e3acd418df6fa))
* **smolagents:** keep recording from failing a call ([20e09d5](https://github.com/future-agi/traceAI/commit/20e09d5556067c899c51fba7b69b431025a37761))
* **smolagents:** mark a run only when its own model has spans ([b740070](https://github.com/future-agi/traceAI/commit/b7400702715df3029b92b183a0d8ef1804a814eb))
* **smolagents:** record model arguments without failing the call ([1a73f1c](https://github.com/future-agi/traceAI/commit/1a73f1c50a4bdaf9f86884f215088b7879b5ded3))
* **smolagents:** record model arguments without failing the call ([036c4b0](https://github.com/future-agi/traceAI/commit/036c4b0abba1eca3588e6051779d61f845fc18d6))
* **smolagents:** the hide settings also cover additional_args ([88d7991](https://github.com/future-agi/traceAI/commit/88d799191d75573214a77c064b1c4088c3de1152))
* **smolagents:** trace streaming model calls and lifecycle ([#440](https://github.com/future-agi/traceAI/issues/440)) ([a61d90d](https://github.com/future-agi/traceAI/commit/a61d90d0f9e625c4e351db30fe78071b152147ce))


### Documentation

* **python:** use one instrumentor per model call ([de8a453](https://github.com/future-agi/traceAI/commit/de8a45315ed295843f2f0d2b03a140d990f49e3e))
* **python:** use one instrumentor per model call ([853cc87](https://github.com/future-agi/traceAI/commit/853cc876985dfe3844954b64abdb7542ff9c95a6))
* say which calls the framework packages record ([324b97e](https://github.com/future-agi/traceAI/commit/324b97ebfe14b89b1bec144dd8bcef27a5ba2f02))
* say which settings uploads follow ([8685397](https://github.com/future-agi/traceAI/commit/8685397404f78b89dfbc762d5f91281bffdca0ce))
</details>

<details><summary>traceai-strands: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-strands-v0.1.2...traceai-strands-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** five integrations need fi-instrumentation-otel 1.5.3 or later ([ff6fc34](https://github.com/future-agi/traceAI/commit/ff6fc34fbc997f55264377e7a7c348bd98e24512))
* **python:** require the fi-instrumentation-otel each package's code uses ([3cfa0b4](https://github.com/future-agi/traceAI/commit/3cfa0b45f71683707013b4cd23e3d864d5415294))
* **python:** require the fi-instrumentation-otel each package's code uses ([6a8da27](https://github.com/future-agi/traceAI/commit/6a8da27dfb1e0e4395be7cbfb5ddec560abd2f71))
</details>

<details><summary>traceai-tavily: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/traceai-tavily-v0.1.1...traceai-tavily-v0.1.2) (2027-01-01)


### Bug Fixes

* **python:** send key-carrying exports over TLS or to a chosen collector (fi-instrumentation-otel 1.5.2) ([04d29e4](https://github.com/future-agi/traceAI/commit/04d29e43ea8c26cf12dead94e8950c35a64f8237))
</details>

<details><summary>traceai-together: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/traceai-together-v0.1.3...traceai-together-v0.1.4) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* **together:** end the span of a cancelled call ([0b968a9](https://github.com/future-agi/traceAI/commit/0b968a92042c398b0d3d3572f9a782c16120fa64))
* **together:** end the span of a cancelled call ([8315c16](https://github.com/future-agi/traceAI/commit/8315c16e8e25a0294854830a3f391c036b216e44))
* **together:** send a generator of messages in full ([df41efe](https://github.com/future-agi/traceAI/commit/df41efe97d5840062c492b811379917e2015f08b))
</details>

<details><summary>traceai-typesafe: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-typesafe-v0.1.0...traceai-typesafe-v0.1.1) (2027-01-01)


### Bug Fixes

* **typesafe:** capture effective request body overrides ([#420](https://github.com/future-agi/traceAI/issues/420)) ([fb65eb3](https://github.com/future-agi/traceAI/commit/fb65eb36a64961cfebb71f59a81f4f494317b520))
</details>

<details><summary>traceai-vertexai: 0.1.13</summary>

## [0.1.13](https://github.com/future-agi/traceAI/compare/traceai-vertexai-v0.1.12...traceai-vertexai-v0.1.13) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* **anthropic,vertexai:** trace beta messages and enforce image attribute settings ([#884](https://github.com/future-agi/traceAI/issues/884)) ([ef6eb91](https://github.com/future-agi/traceAI/commit/ef6eb910c12f8792a44ad0ae5f16150c3e407846))
* **bedrock,portkey,vertexai:** record the request fields of agent, gateway and raw calls ([5e265d2](https://github.com/future-agi/traceAI/commit/5e265d2003c2fe08f3d8038dd42b64b8df0ce64c))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* keep all visible turns in legacy Vertex request spans ([0e2f32f](https://github.com/future-agi/traceAI/commit/0e2f32f001d83080ebdb6ddea13aa835fd3d9dba))
* omit empty legacy Vertex span input ([c063cce](https://github.com/future-agi/traceAI/commit/c063cce1db5fe82930a52d919c9b3d588e108ac1))
* **python:** log missing optional Protect at debug level across instrumentors ([#868](https://github.com/future-agi/traceAI/issues/868)) ([e04d281](https://github.com/future-agi/traceAI/commit/e04d28169e72c8f8a29d634a718653aee0365fac))
* **python:** stop suggesting the legacy wheel for optional Protect tracing ([#722](https://github.com/future-agi/traceAI/issues/722)) ([96aec1b](https://github.com/future-agi/traceAI/commit/96aec1ba42ccfca686701f42bed6d67bce949d17))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
* **vertexai,portkey:** record the whole prediction request and list position tokens ([9aec36f](https://github.com/future-agi/traceAI/commit/9aec36fbc0709d1ca7916def8c58384bbd3a42e3))
* **vertexai:** count 0, False and parameters as input of a request ([d5e818f](https://github.com/future-agi/traceAI/commit/d5e818f87ea48fce59b6064ce8e377e16995392e))
* **vertexai:** keep multi-turn and typed prediction input in legacy spans ([35e2229](https://github.com/future-agi/traceAI/commit/35e2229bdda4e68420411c26bed137b1191fc820))
* **vertexai:** record the input of requests without text parts ([75a0ee9](https://github.com/future-agi/traceAI/commit/75a0ee9751696b51730532479ddd4c775d8f3d5d))
* **vertexai:** record the whole request of a prediction with a prompt ([59532ee](https://github.com/future-agi/traceAI/commit/59532ee16737d77d96896e2d37f1ba8a69fa0d87))
* **vertexai:** retain recognized prediction prompts in span input ([18c3b3b](https://github.com/future-agi/traceAI/commit/18c3b3b4310c81b45b087c8e849a2d6daa0f90bd))
* **vertex:** trace typed prediction content in both SDK clients ([008ce09](https://github.com/future-agi/traceAI/commit/008ce097035fef53935b9fb141194d2839598fc5))


### Documentation

* **changelog:** date every published version still marked pending release ([4085ee3](https://github.com/future-agi/traceAI/commit/4085ee34c8acde120e37d0bfc35f68ffc27c1eb7))
* **changelog:** date every published version still marked pending release ([ad4c9e7](https://github.com/future-agi/traceAI/commit/ad4c9e7353a141f83ad5677fc4f6fbfdf6de12f7))
* fix typos in Python examples ([#945](https://github.com/future-agi/traceAI/issues/945)) ([dbcb38a](https://github.com/future-agi/traceAI/commit/dbcb38a0558ca59bbb7ca6e927b1bfdbb5ee34cf))
</details>

<details><summary>traceai-vllm: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-vllm-v0.1.2...traceai-vllm-v0.1.3) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* **vllm:** finalize async aclose, stream disposal, iterable messages, and raw response handling ([#923](https://github.com/future-agi/traceAI/issues/923)) ([21a86d6](https://github.com/future-agi/traceAI/commit/21a86d6bd0448c004a56ef0121a8ccd3e6f9836f))
</details>

<details><summary>traceai-weaviate: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/traceai-weaviate-v0.1.2...traceai-weaviate-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-xai: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/traceai-xai-v0.1.3...traceai-xai-v0.1.4) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **minimax,xai,deepseek:** export dropped streams and leave every call as it is ([0c00570](https://github.com/future-agi/traceAI/commit/0c00570d66c58aab7236e8ed0b25e73e65bb6cf4))
* **minimax,xai,deepseek:** keep the SDK stream interface and record cancelled calls ([52702cf](https://github.com/future-agi/traceAI/commit/52702cf01f695a74b6b491a9b586f4845ca9bf32))
* **minimax,xai,deepseek:** keep the SDK stream interface and record cancelled calls ([049312b](https://github.com/future-agi/traceAI/commit/049312b4931cc942d85c923e844545f8adb2165e))
* **minimax,xai:** let close() work with the first openai 1.x streams ([8acc055](https://github.com/future-agi/traceAI/commit/8acc0559db912cf6ccccd28ce2bc5549bcc5c26e))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
</details>

<details><summary>npm-traceai-fi-semantic-conventions: 1.4.0</summary>

## [1.4.0](https://github.com/future-agi/traceAI/compare/npm-traceai-fi-semantic-conventions-v1.3.0...npm-traceai-fi-semantic-conventions-v1.4.0) (2027-01-01)


### Features

* **fi-core:** admit host skill-load sources and agent_read evidence ([40d7e17](https://github.com/future-agi/traceAI/commit/40d7e17eb95fb2bc919efecb87d293fb5340875b))
* **fi-core:** admit host skill-load sources and agent_read evidence ([158f723](https://github.com/future-agi/traceAI/commit/158f72326ae6c7214cbfae09f552dc0e811904e7))
* Skills runtime attribution for traces (TypeScript and Python) ([a8fc0ab](https://github.com/future-agi/traceAI/commit/a8fc0abccf525aab925da6d93d882cfa804e9449))
* **typescript:** send Future AGI keys only to allowed destinations over the SDK's own transport ([e84aa91](https://github.com/future-agi/traceAI/commit/e84aa91d39e049edbe4e0eaae5abbf94b321c27f))
</details>

<details><summary>npm-traceai-auto: 0.4.3</summary>

## [0.4.3](https://github.com/future-agi/traceAI/compare/npm-traceai-auto-v0.4.2...npm-traceai-auto-v0.4.3) (2027-01-01)


### Features

* accept the full collector address in FI_TRACES_URL ([e602a58](https://github.com/future-agi/traceAI/commit/e602a5886fe199edd6082b8a46d9175bb1c66745))
* accept the full collector address in FI_TRACES_URL ([015a162](https://github.com/future-agi/traceAI/commit/015a16229954915c847cead87d69f74c6599a735))
* **apollo-graphql:** add privacy-safe Apollo Server 4 and 5 tracing package ([#906](https://github.com/future-agi/traceAI/issues/906)) ([1542d8b](https://github.com/future-agi/traceAI/commit/1542d8b94cf7a0b2e81e4bbe4846c2fe5ab52d28))
* **auto:** add opt-in Omega OTLP/HTTP destination preset for TypeScript and Python ([#962](https://github.com/future-agi/traceAI/issues/962)) ([7f3f739](https://github.com/future-agi/traceAI/commit/7f3f73931b8dac94a1a85613bf2823b77835c859))
* FI_TRACES_URL in every TypeScript package that builds the trace address ([1b9fe33](https://github.com/future-agi/traceAI/commit/1b9fe337febd975be572a20adc146adf2c145fda))
* keep the address of an MCP server readable in the span ([350a82a](https://github.com/future-agi/traceAI/commit/350a82a48ed1c83d6c8c86ea263f49b82b3f9aae))
* leave request fields that can hold credentials out of the span ([42d361d](https://github.com/future-agi/traceAI/commit/42d361dd976994f8142004918554338bbe165b9a))
* one rule for FI_TRACES_URL in every package that builds the address ([c0596b3](https://github.com/future-agi/traceAI/commit/c0596b3df2152314836d3b23ef633c860088d393))
* one rule for remote MCP servers in recorded requests ([2e6f576](https://github.com/future-agi/traceAI/commit/2e6f576b0b00fa3b2f3e506c4ff6dde685c83d95))
* **privacy:** hide overlapping registered values and escaped spellings in every runtime ([0e7d0cd](https://github.com/future-agi/traceAI/commit/0e7d0cd597e845143aa575dbd0f48897568240b8))
* **privacy:** record source positions through URL rewrites across all six runtimes ([#956](https://github.com/future-agi/traceAI/issues/956)) ([a1277f3](https://github.com/future-agi/traceAI/commit/a1277f328271467a4c6366b126f63e0498f7051a))


### Bug Fixes

* an unusable address in the environment never stops the application ([67b8fac](https://github.com/future-agi/traceAI/commit/67b8fac5f0c60d7cc92595e8337307bdd8982695))
* **auto,flue,vitest-evals:** send traces to FI_TRACES_URL when it is set ([32ab855](https://github.com/future-agi/traceAI/commit/32ab855920b67e4e96c9a86ac5b328e24d8b2ccc))
* **auto,ollama,together,mcp:** keep existing setups working after an update ([7053d8f](https://github.com/future-agi/traceAI/commit/7053d8f57bfb09e281eacff37ee98e645265377d))
* **auto:** ignore an unknown destination with one warning ([91f256b](https://github.com/future-agi/traceAI/commit/91f256bb09f66d345c1dde98d4a8f69b91a574a1))
* **auto:** keep https trace propagation on Node 22.24 ([bda3b9c](https://github.com/future-agi/traceAI/commit/bda3b9cd9a382822a17c62bc19651fe837f5cce4))
* **auto:** keep https trace propagation on Node 22.24 ([badafb2](https://github.com/future-agi/traceAI/commit/badafb23db0e14a4ff1d936bc235bfa2dfcb99d6))
* **auto:** name the agent's own export path for context values ([3d21e38](https://github.com/future-agi/traceAI/commit/3d21e382a77f0215c7d0aa6ae533abccca3de541))
* **auto:** opt-in trace propagation on Node 24.24 and 26 ([d561fba](https://github.com/future-agi/traceAI/commit/d561fbac8d5621df7ae0aa821ac1144b00c773d8))
* **auto:** read the https agents' addRequest without evaluating it ([44037e4](https://github.com/future-agi/traceAI/commit/44037e4e83c97c47eefff4d172c212b0a3aebbe2))
* **auto:** recognize the header and option maps of Node 24.24 and 26 ([9179753](https://github.com/future-agi/traceAI/commit/9179753de981e0444f33908dce699bfe3b8ed6c1))
* **auto:** treat a stream read up to [DONE] as complete ([2cb6ecb](https://github.com/future-agi/traceAI/commit/2cb6ecb8bdcca86c7f46a1de07e59274e6d52241))
* **auto:** treat a stream read up to [DONE] as complete ([0fa14bc](https://github.com/future-agi/traceAI/commit/0fa14bc76b5d0b9a1f717d3c68c4c2c4393fd2c7))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** join the text rules with the settings of [#1048](https://github.com/future-agi/traceAI/issues/1048), [#1082](https://github.com/future-agi/traceAI/issues/1082) and [#1086](https://github.com/future-agi/traceAI/issues/1086) ([02a1bf3](https://github.com/future-agi/traceAI/commit/02a1bf3cfdb368d311f988973ada05d7fd9aef9b))
* **fi-core:** keep context values on the spans of FITracer only ([75ce428](https://github.com/future-agi/traceAI/commit/75ce4289e395945168e5d5b756d4fe34c83f2181))
* **flue:** package native tracing configuration and lifecycle ([#880](https://github.com/future-agi/traceAI/issues/880)) ([095401f](https://github.com/future-agi/traceAI/commit/095401ffafcd695b8fdc469b17bccb64dc482eee))
* **genkit:** enforce error and content privacy on native spans ([#898](https://github.com/future-agi/traceAI/issues/898)) ([54bec59](https://github.com/future-agi/traceAI/commit/54bec590c9248bb19a9b2530dcf47bb105fdaffb))
* **instrumentation:** align plain-HTTP private-host transport rules and oracle conformance ([#805](https://github.com/future-agi/traceAI/issues/805)) ([c060795](https://github.com/future-agi/traceAI/commit/c060795995159d0c9ba4e4b9835a3d8f886f0cd5))
* **openrouter-agent:** package official lifecycle tracing hooks ([#415](https://github.com/future-agi/traceAI/issues/415)) ([f8197d2](https://github.com/future-agi/traceAI/commit/f8197d2f18ac0e9a5cde24b6d20f8d70afcfa053))
* **privacy:** captured tool texts keep the credential pair rule ([6f28106](https://github.com/future-agi/traceAI/commit/6f28106adff24877c9ca83d384d36354b3daddc5))
* **privacy:** end a quoted credential value at its closing quote ([#842](https://github.com/future-agi/traceAI/issues/842)) ([6b5a059](https://github.com/future-agi/traceAI/commit/6b5a059c557039c38aaada30ce6e58dda9737f2e))
* **privacy:** hide credential pairs and registered secrets in exports ([cb04244](https://github.com/future-agi/traceAI/commit/cb04244b435d337b53ba0217b29b98566dae2989))
* **privacy:** hide credential pairs and registered secrets in exports ([83f1d4f](https://github.com/future-agi/traceAI/commit/83f1d4f75349fee74c0a3cd2320b104bcde1f6a9))
* **privacy:** keep public text beside a masked credential ([0bfa6a7](https://github.com/future-agi/traceAI/commit/0bfa6a7cb56a4d7f5ac8f4d69bec289e5097c371))
* **privacy:** keep short names such as __end__ readable in every zero-code agent ([a258b37](https://github.com/future-agi/traceAI/commit/a258b37b7a91923b39d45274b79a01f2c0266045))
* **privacy:** read credentials in a text before the key markers are written ([7f25ddb](https://github.com/future-agi/traceAI/commit/7f25ddb0402f5854a23c1325b839d7d366274891))
* **privacy:** recognise MP3 data from 64 characters on in every zero-code agent ([babd854](https://github.com/future-agi/traceAI/commit/babd85454c6669f20942f77d9b0827b0850bfbc2))
* **privacy:** redact credential pair values when a registered secret ends at or crosses the separator ([#961](https://github.com/future-agi/traceAI/issues/961)) ([c9c18b7](https://github.com/future-agi/traceAI/commit/c9c18b7eb8d634a01038fefcf364c5ca985acc6e))
* **privacy:** texts with JSON and a registered secret keep their words ([efc13a4](https://github.com/future-agi/traceAI/commit/efc13a443483c21f4db2c61b88ed2dde072c8438))
* **typescript:** read MCP tools in every item of the input ([54a597e](https://github.com/future-agi/traceAI/commit/54a597e33f8f778b9a516653166e1add680f769c))
* **typescript:** record more kinds of MCP tools by the same rule ([242ba99](https://github.com/future-agi/traceAI/commit/242ba9903f3eb0749c4332daf0da53c8998069ed))


### Reverts

* quoted credential value end ([#845](https://github.com/future-agi/traceAI/issues/845)) ([eb8e696](https://github.com/future-agi/traceAI/commit/eb8e696cbe38b4d4260f50faa4397983ce4de8db))
</details>

<details><summary>npm-traceai-bedrock: 0.2.2</summary>

## [0.2.2](https://github.com/future-agi/traceAI/compare/npm-traceai-bedrock-v0.2.1...npm-traceai-bedrock-v0.2.2) (2027-01-01)


### Features

* **bedrock:** end unread agent completion spans on GC and keep error text out of span status ([#816](https://github.com/future-agi/traceAI/issues/816)) ([6e7e3a1](https://github.com/future-agi/traceAI/commit/6e7e3a1ce35aae6c7fc5627e36e7085e17ab6ed5))
* **bedrock:** trace ConverseStreamCommand ([57dd88e](https://github.com/future-agi/traceAI/commit/57dd88ee14b85ba1731c1c45c894475f568209ad))
* **bedrock:** trace ConverseStreamCommand ([dd1c0e2](https://github.com/future-agi/traceAI/commit/dd1c0e2b6d383385538e3e7bdc6b75ea59835224))


### Bug Fixes

* **bedrock:** give the reason of a failed agent step in the span status again ([002e206](https://github.com/future-agi/traceAI/commit/002e2065ee0a6dc65497ff1aee9d416608ff8d39))
* **bedrock:** give the reason of a failed agent step in the span status again ([c296b07](https://github.com/future-agi/traceAI/commit/c296b07a0b798351cb826fe83be1d8aa6646114a))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-beeai: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-beeai-v0.1.2...npm-traceai-beeai-v0.1.3) (2027-01-01)


### Features

* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))
</details>

<details><summary>npm-traceai-cerebras: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-cerebras-v0.1.2...npm-traceai-cerebras-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **cerebras:** leave raw.output out of a very long stream ([c8ddfec](https://github.com/future-agi/traceAI/commit/c8ddfecd040c845b0b7d8990e4f74ad17d670d7f))
* **cerebras:** record a stream as one joined answer in raw.output ([8ef1bff](https://github.com/future-agi/traceAI/commit/8ef1bff8b4a18f87153f8e7c87385688d8460553))
* **cerebras:** record a stream as one joined answer in raw.output ([2fceb91](https://github.com/future-agi/traceAI/commit/2fceb916a6ad9dcd87a041f434747fa151f85d02))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))


### Performance Improvements

* **typescript:** write the attributes of a stream once, when it ends ([fc5b85f](https://github.com/future-agi/traceAI/commit/fc5b85fc978d231abaa19d06a3063a36670b2a40))
* **typescript:** write the attributes of a stream once, when it ends ([da20ee4](https://github.com/future-agi/traceAI/commit/da20ee471617fd0d6d39cd9cb49bd0d9b914b744))
</details>

<details><summary>npm-traceai-claude-agent-sdk: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-claude-agent-sdk-v0.1.0...npm-traceai-claude-agent-sdk-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **claude-agent-sdk:** count stopped queries and sessions in a store ([4659e01](https://github.com/future-agi/traceAI/commit/4659e01efd3aec88fe56303b190aa7feb5c405ef))
* **fi-core:** export integration session ids as set ([260ecbb](https://github.com/future-agi/traceAI/commit/260ecbb56beb8e92a751e8c30a62db11ee3b84f4))
* **fi-core:** keep session and user context on spans and export identity as set ([c46646c](https://github.com/future-agi/traceAI/commit/c46646c74e003e6e0a743bb095887e9748ce8863))
* **ts-claude-agent-sdk:** count a resumed session from the total in its transcript ([27ddd3a](https://github.com/future-agi/traceAI/commit/27ddd3a622dee9ea4c1bfa80d66e683dccf3eb9f))
* **ts-claude-agent-sdk:** count a resumed session from the total in its transcript ([59084cc](https://github.com/future-agi/traceAI/commit/59084cc9694e6cb6ade1ff6bd4ba882347ad3d9e))
* **ts-claude-agent-sdk:** count a stopped query by its own entries in the transcript ([e716460](https://github.com/future-agi/traceAI/commit/e71646099b905eae12bc714d11f6d67dc8e74bba))
* **ts-claude-agent-sdk:** count the events of a monitor once ([47dadb7](https://github.com/future-agi/traceAI/commit/47dadb7edaec8df3dbcadcde096def9f1bbb8b49))
* **ts-claude-agent-sdk:** count what Claude Code uses after a result with the next query ([e037c3a](https://github.com/future-agi/traceAI/commit/e037c3a16f13ba6a9816ab83afb79bd078b77ea4))
* **ts-claude-agent-sdk:** do not mark a query whose own agent ended between two steps ([00c833e](https://github.com/future-agi/traceAI/commit/00c833eec3b721c3bb6dd19df4c8ea097c9db292))
* **ts-claude-agent-sdk:** mark a query that ends while any task runs in the background ([e0b1cd7](https://github.com/future-agi/traceAI/commit/e0b1cd74c6feba739bc88c5683336064e7e4992d))
* **ts-claude-agent-sdk:** read any session store without changing what the SDK sees ([5be00ac](https://github.com/future-agi/traceAI/commit/5be00ac6c9b5d231317ab24b434fc1bea797a41d))
</details>

<details><summary>npm-traceai-codex-sdk: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-codex-sdk-v0.1.1...npm-traceai-codex-sdk-v0.1.2) (2027-01-01)


### Bug Fixes

* **ci:** align release contracts and preserve audio cache counts ([#620](https://github.com/future-agi/traceAI/issues/620)) ([3e96029](https://github.com/future-agi/traceAI/commit/3e96029209231463ffc7f01087345de65ea66023))
* **codex-sdk,cursor-sdk:** child spans carry the root span's conversation id ([#813](https://github.com/future-agi/traceAI/issues/813)) ([92cf600](https://github.com/future-agi/traceAI/commit/92cf600e78b6cd62e0135d07702d210ef1e5fe44))
* **fi-core:** keep session and user context on spans and export identity as set ([c46646c](https://github.com/future-agi/traceAI/commit/c46646c74e003e6e0a743bb095887e9748ce8863))
</details>

<details><summary>npm-traceai-cohere: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-cohere-v0.1.2...npm-traceai-cohere-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([d47003d](https://github.com/future-agi/traceAI/commit/d47003d28bda088fa3e15d6a07e13c572b011d9b))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([3efb02d](https://github.com/future-agi/traceAI/commit/3efb02da9a520c070b79052d670f0eaf473e57c9))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-cursor-sdk: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-cursor-sdk-v0.1.1...npm-traceai-cursor-sdk-v0.1.2) (2027-01-01)


### Bug Fixes

* **codex-sdk,cursor-sdk:** child spans carry the root span's conversation id ([#813](https://github.com/future-agi/traceAI/issues/813)) ([92cf600](https://github.com/future-agi/traceAI/commit/92cf600e78b6cd62e0135d07702d210ef1e5fe44))
* **fi-core:** keep session and user context on spans and export identity as set ([c46646c](https://github.com/future-agi/traceAI/commit/c46646c74e003e6e0a743bb095887e9748ce8863))
</details>

<details><summary>npm-traceai-deepseek: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-deepseek-v0.1.2...npm-traceai-deepseek-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **openai,vllm,deepseek,xai:** keep recording from changing a stream ([f563972](https://github.com/future-agi/traceAI/commit/f563972d1d719671b8091077b8b7630322baa1c3))
* **openai:** trace streamed chat completions on current openai SDK releases ([416033d](https://github.com/future-agi/traceAI/commit/416033d110a65d96d6a44ad185a0b0d458240b75))
* **openai:** trace streamed chat completions on current openai SDK releases ([bfc4850](https://github.com/future-agi/traceAI/commit/bfc485072f56026e9ad7b049f85f22fbf0566ec7))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
</details>

<details><summary>npm-traceai-genkit: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-genkit-v0.1.2...npm-traceai-genkit-v0.1.3) (2027-01-01)


### Features

* **fi-core:** spans with a session carry gen_ai.conversation.id (lands [#813](https://github.com/future-agi/traceAI/issues/813) with QA fixes) ([6e2dddd](https://github.com/future-agi/traceAI/commit/6e2ddddfd423ddd176c878292a11cfe5508cbf93))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** keep context values on the spans of FITracer only ([ccf7229](https://github.com/future-agi/traceAI/commit/ccf72294432c78b5ef4e23d4dc2656f4eeaa7e58))
* **fi-core:** keep context values on the spans of FITracer only ([75ce428](https://github.com/future-agi/traceAI/commit/75ce4289e395945168e5d5b756d4fe34c83f2181))
* **genkit:** enforce error and content privacy on native spans ([#898](https://github.com/future-agi/traceAI/issues/898)) ([54bec59](https://github.com/future-agi/traceAI/commit/54bec590c9248bb19a9b2530dcf47bb105fdaffb))
</details>

<details><summary>npm-traceai-fi-instrumentation-google-adk: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/npm-traceai-fi-instrumentation-google-adk-v0.1.3...npm-traceai-fi-instrumentation-google-adk-v0.1.4) (2027-01-01)


### Features

* accept the full collector address in FI_TRACES_URL ([e602a58](https://github.com/future-agi/traceAI/commit/e602a5886fe199edd6082b8a46d9175bb1c66745))
* accept the full collector address in FI_TRACES_URL ([015a162](https://github.com/future-agi/traceAI/commit/015a16229954915c847cead87d69f74c6599a735))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **google-adk:** a null or blank endpoint counts as not given ([56ff9d3](https://github.com/future-agi/traceAI/commit/56ff9d30c0e429df54a70e54675974d1291a4e02))
* **google-adk:** accept private hosts and blank variables in configure() ([a687228](https://github.com/future-agi/traceAI/commit/a687228187abc28be50436d20077df4a92b509f6))
* **google-adk:** accept the full address in FI_TRACES_URL ([3004a53](https://github.com/future-agi/traceAI/commit/3004a5374d615ae2002e6c413fe2d385fadac537))
* **google-adk:** configure() follows FI_BASE_URL and FI_TRACES_URL ([6e5bc2c](https://github.com/future-agi/traceAI/commit/6e5bc2c25bb99e3c872cbc4f4b240b43ba539f05))
* **google-adk:** configure() follows FI_BASE_URL and FI_TRACES_URL ([7ed9f3f](https://github.com/future-agi/traceAI/commit/7ed9f3f240f8b325f30df19a49b4bb8ec759538b))
* **google-adk:** record content and token details from ADK 2.5 and later ([d3f5f38](https://github.com/future-agi/traceAI/commit/d3f5f38dc7821a7c4113ce293863d275cb10ed3f))
* **google-adk:** record content and token details from ADK 2.5 and later ([c981061](https://github.com/future-agi/traceAI/commit/c981061961fb1cd3b43c572fe23d2a3f1e66219f))
* **traceai:** harden secret redaction parity, oversized attribute handling, Open WebUI 0.14, Vitest 5, and packaging ([#864](https://github.com/future-agi/traceAI/issues/864)) ([8876395](https://github.com/future-agi/traceAI/commit/88763954c7579d67243b0b4cb72ff2833d1730f5))
</details>

<details><summary>npm-traceai-google-genai: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-google-genai-v0.1.1...npm-traceai-google-genai-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([d47003d](https://github.com/future-agi/traceAI/commit/d47003d28bda088fa3e15d6a07e13c572b011d9b))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([3efb02d](https://github.com/future-agi/traceAI/commit/3efb02da9a520c070b79052d670f0eaf473e57c9))
* **ci:** align release contracts and preserve audio cache counts ([#620](https://github.com/future-agi/traceAI/issues/620)) ([3e96029](https://github.com/future-agi/traceAI/commit/3e96029209231463ffc7f01087345de65ea66023))
* **google-genai:** preserve legacy SDK privacy and call contracts (lands [#516](https://github.com/future-agi/traceAI/issues/516) with QA fixes) ([22bf460](https://github.com/future-agi/traceAI/commit/22bf460a01b73c5cda4f511e1003d2e2374ba9f4))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-google-genai-sdk: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-google-genai-sdk-v0.1.0...npm-traceai-google-genai-sdk-v0.1.1) (2027-01-01)


### Bug Fixes

* **ci:** align release contracts and preserve audio cache counts ([#620](https://github.com/future-agi/traceAI/issues/620)) ([3e96029](https://github.com/future-agi/traceAI/commit/3e96029209231463ffc7f01087345de65ea66023))
</details>

<details><summary>npm-traceai-groq: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-groq-v0.1.1...npm-traceai-groq-v0.1.2) (2027-01-01)


### Features

* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([d47003d](https://github.com/future-agi/traceAI/commit/d47003d28bda088fa3e15d6a07e13c572b011d9b))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([3efb02d](https://github.com/future-agi/traceAI/commit/3efb02da9a520c070b79052d670f0eaf473e57c9))
* **groq:** record a call's own request once in the zero-code agent ([0f8f6b2](https://github.com/future-agi/traceAI/commit/0f8f6b22be2d13dab99f906e34f8579dbf7fc68f))
* **typescript:** deliver every stream chunk in the Together, Groq and Portkey packages ([0651ca1](https://github.com/future-agi/traceAI/commit/0651ca16beef8ef34062f939cd5a29f60ac437cc))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-guardrails: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-guardrails-v0.1.2...npm-traceai-guardrails-v0.1.3) (2027-01-01)


### Bug Fixes

* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
</details>

<details><summary>npm-traceai-huggingface: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-huggingface-v0.1.1...npm-traceai-huggingface-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **huggingface:** join streamed tool calls by index and accept a single object ([8b263d8](https://github.com/future-agi/traceAI/commit/8b263d8e9c4e7276bee854a423c1100b9e0cdb26))
* **huggingface:** record tool calls in chat messages ([b59d421](https://github.com/future-agi/traceAI/commit/b59d4212df2a805bc0222860ec7783ba3cc04331))
* **huggingface:** record tool calls in chat messages ([05b93e8](https://github.com/future-agi/traceAI/commit/05b93e8aea7591a8c808cd3e04950e9724dbde5e))
* **huggingface:** trace TypeScript SDK instance methods ([#386](https://github.com/future-agi/traceAI/issues/386)) ([3117fab](https://github.com/future-agi/traceAI/commit/3117fabe744874f1e32ec137f9af778400f0223c))
* **typescript:** deliver every stream chunk in the Together, Groq and Portkey packages ([0651ca1](https://github.com/future-agi/traceAI/commit/0651ca16beef8ef34062f939cd5a29f60ac437cc))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))


### Performance Improvements

* **typescript:** write the attributes of a stream once, when it ends ([fc5b85f](https://github.com/future-agi/traceAI/commit/fc5b85fc978d231abaa19d06a3063a36670b2a40))
* **typescript:** write the attributes of a stream once, when it ends ([da20ee4](https://github.com/future-agi/traceAI/commit/da20ee471617fd0d6d39cd9cb49bd0d9b914b744))
</details>

<details><summary>npm-traceai-langchain: 0.1.9</summary>

## [0.1.9](https://github.com/future-agi/traceAI/compare/npm-traceai-langchain-v0.1.8...npm-traceai-langchain-v0.1.9) (2027-01-01)


### Features

* keep the address of an MCP server readable in the span ([350a82a](https://github.com/future-agi/traceAI/commit/350a82a48ed1c83d6c8c86ea263f49b82b3f9aae))
* leave request fields that can hold credentials out of the span ([42d361d](https://github.com/future-agi/traceAI/commit/42d361dd976994f8142004918554338bbe165b9a))
* one rule for remote MCP servers in recorded requests ([2e6f576](https://github.com/future-agi/traceAI/commit/2e6f576b0b00fa3b2f3e506c4ff6dde685c83d95))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** register() leaves added exporters and request headers to the application ([01b15e8](https://github.com/future-agi/traceAI/commit/01b15e8ce8f7c4baa8c65bb220583d3ab63eab9b))
* **fi-core:** register() leaves added exporters and request headers to the application ([ebb57a6](https://github.com/future-agi/traceAI/commit/ebb57a6a3cd3f1801b58ccda567c14af32b48176))
* **langchain:** keep metadata set on the context next to the run's ([a47b6bb](https://github.com/future-agi/traceAI/commit/a47b6bbb6655e1f0da197af9a6279152931ab577))
* **langchain:** keep metadata set on the context next to the run's ([b549985](https://github.com/future-agi/traceAI/commit/b549985a1c645e1fd41f777e42430da4e3f7eb06))
* **mcp,langchain:** respect a registered propagator that sends nothing ([33b59c0](https://github.com/future-agi/traceAI/commit/33b59c0316de31b0b85b1c7524649b4842bb8cc4))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-fi-instrumentation-livekit: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-fi-instrumentation-livekit-v0.1.1...npm-traceai-fi-instrumentation-livekit-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **livekit:** name rooms, record the call length, make frame spans optional ([37a2ad7](https://github.com/future-agi/traceAI/commit/37a2ad7eab12aa7e3995ff1915c737f006e1f567))
* **livekit:** name rooms, record the call length, make frame spans optional ([b8a534e](https://github.com/future-agi/traceAI/commit/b8a534e61ad170f9a54515a895b7e4b7df3568cf))
* **livekit:** trace real client and current RTC SDK operations ([#539](https://github.com/future-agi/traceAI/issues/539)) ([c9bf29a](https://github.com/future-agi/traceAI/commit/c9bf29a8635f7a842f9f39465f6ef7fdf3215153))
</details>

<details><summary>npm-traceai-llamaindex: 0.1.5</summary>

## [0.1.5](https://github.com/future-agi/traceAI/compare/npm-traceai-llamaindex-v0.1.4...npm-traceai-llamaindex-v0.1.5) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-mastra: 0.2.5</summary>

## [0.2.5](https://github.com/future-agi/traceAI/compare/npm-traceai-mastra-v0.2.4...npm-traceai-mastra-v0.2.5) (2027-01-01)


### Features

* accept the full collector address in FI_TRACES_URL ([e602a58](https://github.com/future-agi/traceAI/commit/e602a5886fe199edd6082b8a46d9175bb1c66745))
* accept the full collector address in FI_TRACES_URL ([015a162](https://github.com/future-agi/traceAI/commit/015a16229954915c847cead87d69f74c6599a735))
* FI_TRACES_URL in every TypeScript package that builds the trace address ([1b9fe33](https://github.com/future-agi/traceAI/commit/1b9fe337febd975be572a20adc146adf2c145fda))
* one rule for FI_TRACES_URL in every package that builds the address ([c0596b3](https://github.com/future-agi/traceAI/commit/c0596b3df2152314836d3b23ef633c860088d393))


### Bug Fixes

* an unusable address in the environment never stops the application ([67b8fac](https://github.com/future-agi/traceAI/commit/67b8fac5f0c60d7cc92595e8337307bdd8982695))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-mcp: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/npm-traceai-mcp-v0.1.3...npm-traceai-mcp-v0.1.4) (2027-01-01)


### Features

* **mcp:** add opt-in FastMCP operation tracing ([#941](https://github.com/future-agi/traceAI/issues/941)) ([671a040](https://github.com/future-agi/traceAI/commit/671a0400324613e9c57fbc2eefbae4c8e6daa90a))


### Bug Fixes

* **auto,ollama,together,mcp:** keep existing setups working after an update ([7053d8f](https://github.com/future-agi/traceAI/commit/7053d8f57bfb09e281eacff37ee98e645265377d))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** register() leaves added exporters and request headers to the application ([01b15e8](https://github.com/future-agi/traceAI/commit/01b15e8ce8f7c4baa8c65bb220583d3ab63eab9b))
* **fi-core:** register() leaves added exporters and request headers to the application ([ebb57a6](https://github.com/future-agi/traceAI/commit/ebb57a6a3cd3f1801b58ccda567c14af32b48176))
* **mcp,langchain:** respect a registered propagator that sends nothing ([33b59c0](https://github.com/future-agi/traceAI/commit/33b59c0316de31b0b85b1c7524649b4842bb8cc4))
* **mcp:** support current TypeScript server transports ([#403](https://github.com/future-agi/traceAI/issues/403)) ([cd45fa7](https://github.com/future-agi/traceAI/commit/cd45fa707e5deb91980620eca36586223b0764b5))
* **ollama,together,mcp:** install next to the SDK releases the published packages accept ([f511aab](https://github.com/future-agi/traceAI/commit/f511aabe815a7b7458a02657ef3bf42c2fb35f5a))
</details>

<details><summary>npm-traceai-milvus: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-milvus-v0.1.1...npm-traceai-milvus-v0.1.2) (2027-01-01)


### Bug Fixes

* **milvus:** restore TypeScript tracing lifecycle and saved aliases ([#405](https://github.com/future-agi/traceAI/issues/405)) ([5fb0b9a](https://github.com/future-agi/traceAI/commit/5fb0b9af85799c717bc7c91efa56d28fb63a6ad7))
</details>

<details><summary>npm-traceai-mistral: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-mistral-v0.1.1...npm-traceai-mistral-v0.1.2) (2027-01-01)


### Features

* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))
* zero-code auto-instrumentation release ([6a3cc76](https://github.com/future-agi/traceAI/commit/6a3cc7681afdb7072e5599894ed7f12a35efb884))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([d47003d](https://github.com/future-agi/traceAI/commit/d47003d28bda088fa3e15d6a07e13c572b011d9b))
* **build:** leave tests out of the cohere, google-genai, groq and mistral packages ([3efb02d](https://github.com/future-agi/traceAI/commit/3efb02da9a520c070b79052d670f0eaf473e57c9))
* **mistral:** record a call's own request once in the zero-code agent ([a6512c7](https://github.com/future-agi/traceAI/commit/a6512c7a4a994800b61966bef142c53204dfb127))
</details>

<details><summary>npm-traceai-mongodb: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-mongodb-v0.1.2...npm-traceai-mongodb-v0.1.3) (2027-01-01)


### Features

* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* **mongodb:** add a vectorOnly option that traces only vector search commands ([c8e27a6](https://github.com/future-agi/traceAI/commit/c8e27a66d5cc5fd083449c25c304b4ef8e5961a9))
* **mongodb:** vectorOnly finds vector search in sub-pipelines and the vectorSearch operator ([9287a4f](https://github.com/future-agi/traceAI/commit/9287a4f04834b9db47181a4304316a8ff5b387e8))
</details>

<details><summary>npm-traceai-ollama: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-ollama-v0.1.2...npm-traceai-ollama-v0.1.3) (2027-01-01)


### Bug Fixes

* **auto,ollama,together,mcp:** keep existing setups working after an update ([7053d8f](https://github.com/future-agi/traceAI/commit/7053d8f57bfb09e281eacff37ee98e645265377d))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **ollama,together,mcp:** install next to the SDK releases the published packages accept ([f511aab](https://github.com/future-agi/traceAI/commit/f511aabe815a7b7458a02657ef3bf42c2fb35f5a))
* **ollama:** raise peer floor to &gt;=0.4.9 and gate per-stream abort contracts ([#894](https://github.com/future-agi/traceAI/issues/894)) ([05f3b3b](https://github.com/future-agi/traceAI/commit/05f3b3b1287913d9ce6120ba686f73958d69bf1e))
* **typescript:** deliver every stream chunk in the Together, Groq and Portkey packages ([0651ca1](https://github.com/future-agi/traceAI/commit/0651ca16beef8ef34062f939cd5a29f60ac437cc))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-openai: 0.1.19</summary>

## [0.1.19](https://github.com/future-agi/traceAI/compare/npm-traceai-openai-v0.1.18...npm-traceai-openai-v0.1.19) (2027-01-01)


### Features

* one rule for remote MCP servers in recorded requests ([2e6f576](https://github.com/future-agi/traceAI/commit/2e6f576b0b00fa3b2f3e506c4ff6dde685c83d95))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** keep context values on the spans of FITracer only ([ccf7229](https://github.com/future-agi/traceAI/commit/ccf72294432c78b5ef4e23d4dc2656f4eeaa7e58))
* **fi-core:** keep context values on the spans of FITracer only ([75ce428](https://github.com/future-agi/traceAI/commit/75ce4289e395945168e5d5b756d4fe34c83f2181))
* **fi-core:** keep session and user context on spans and export identity as set ([c46646c](https://github.com/future-agi/traceAI/commit/c46646c74e003e6e0a743bb095887e9748ce8863))
* **openai,vllm,deepseek,xai:** keep recording from changing a stream ([f563972](https://github.com/future-agi/traceAI/commit/f563972d1d719671b8091077b8b7630322baa1c3))
* **openai:** accept the module namespace in manuallyInstrument types ([26b02a1](https://github.com/future-agi/traceAI/commit/26b02a100d9e8c949528734c6dcae26acd0825ac))
* **openai:** attribute dedicated Baseten TypeScript endpoints ([#336](https://github.com/future-agi/traceAI/issues/336)) ([4d3e2b4](https://github.com/future-agi/traceAI/commit/4d3e2b4458266f7a11786338e64f10ce0cbb952e))
* **openai:** keep a program running when a request nobody waits for fails ([3127372](https://github.com/future-agi/traceAI/commit/3127372e921c6e4747a4ffe9c356cb501acad410))
* **openai:** keep dropped request rejections visible ([dbce3af](https://github.com/future-agi/traceAI/commit/dbce3af8235420545dc77f55c9270ffad11ea4b7))
* **openai:** trace streamed chat completions on current openai SDK releases ([416033d](https://github.com/future-agi/traceAI/commit/416033d110a65d96d6a44ad185a0b0d458240b75))
* **openai:** trace streamed chat completions on current openai SDK releases ([bfc4850](https://github.com/future-agi/traceAI/commit/bfc485072f56026e9ad7b049f85f22fbf0566ec7))
* **traceai:** harden secret redaction parity, oversized attribute handling, Open WebUI 0.14, Vitest 5, and packaging ([#864](https://github.com/future-agi/traceAI/issues/864)) ([8876395](https://github.com/future-agi/traceAI/commit/88763954c7579d67243b0b4cb72ff2833d1730f5))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **typescript:** read MCP tools in every item of the input ([54a597e](https://github.com/future-agi/traceAI/commit/54a597e33f8f778b9a516653166e1add680f769c))
* **typescript:** record more kinds of MCP tools by the same rule ([242ba99](https://github.com/future-agi/traceAI/commit/242ba9903f3eb0749c4332daf0da53c8998069ed))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-openai-agents: 0.2.2</summary>

## [0.2.2](https://github.com/future-agi/traceAI/compare/npm-traceai-openai-agents-v0.2.1...npm-traceai-openai-agents-v0.2.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **openai-agents:** a workflow that recovers from an error ends with OK ([25cee2e](https://github.com/future-agi/traceAI/commit/25cee2e90c9966c7721ed9444bff6044a02b5445))
* **openai-agents:** export the root span of a failed run ([9f9cc28](https://github.com/future-agi/traceAI/commit/9f9cc281a3f1daf08329016779bd61a96ca5d889))
* **openai-agents:** export the root span of a failed run ([e771edf](https://github.com/future-agi/traceAI/commit/e771edf35596dee16dce9e754e7c60bc2fa6585c))
* **openai-agents:** keep a failed trace open while its workflow can go on ([675eee9](https://github.com/future-agi/traceAI/commit/675eee96e2358883c3294f56be2c6a43efb53515))
* **openai-agents:** keep the lines of the application in the stack of a refused stream ([a69960d](https://github.com/future-agi/traceAI/commit/a69960dec32a9d3f476e6e6de79b76a8d7bd131e))
* **openai-agents:** let the result of a streamed run decide its status ([91a25a1](https://github.com/future-agi/traceAI/commit/91a25a156f679a9df8bb9e710f06fe30b940d4ce))
* **openai-agents:** never end the root span while the workflow still runs ([f47ae9f](https://github.com/future-agi/traceAI/commit/f47ae9f943d4f9d768a36010b3bc74720a8c6001))
* **openai-agents:** preserve TypeScript processor semantics and lifecycle ([#408](https://github.com/future-agi/traceAI/issues/408)) ([919a3fa](https://github.com/future-agi/traceAI/commit/919a3faa57838853ea9b509c197a7953c7ecb4dc))
* **openai-agents:** record what the SDK says about each step in raw.input again ([aae30e5](https://github.com/future-agi/traceAI/commit/aae30e59703f8201d628e8d7153301ce6fba929d))
* **openai-agents:** record what the SDK says about each step in raw.input again ([068d667](https://github.com/future-agi/traceAI/commit/068d6678f8a797c48a6b4dec2dd8e73fe18d33fa))
* **openai-agents:** report a workflow that caught its error as OK ([cb2411f](https://github.com/future-agi/traceAI/commit/cb2411f51afad33f03bd36fa16586b8c19bd777d))
* **openai-agents:** report a workflow that caught its error as OK ([a96a84b](https://github.com/future-agi/traceAI/commit/a96a84b82d3254215ec70f7f522d8d7ff0872bc5))
* **traceai:** harden secret redaction parity, oversized attribute handling, Open WebUI 0.14, Vitest 5, and packaging ([#864](https://github.com/future-agi/traceAI/issues/864)) ([8876395](https://github.com/future-agi/traceAI/commit/88763954c7579d67243b0b4cb72ff2833d1730f5))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
</details>

<details><summary>npm-traceai-pi-coding-agent: 0.2.1</summary>

## [0.2.1](https://github.com/future-agi/traceAI/compare/npm-traceai-pi-coding-agent-v0.2.0...npm-traceai-pi-coding-agent-v0.2.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* correct registry metadata tests and standalone tracing recipes ([0f797ea](https://github.com/future-agi/traceAI/commit/0f797ea6f3c4fe3e4f636ea5a8ceb4677e35c4c6))
* **fi-core:** export integration session ids as set ([260ecbb](https://github.com/future-agi/traceAI/commit/260ecbb56beb8e92a751e8c30a62db11ee3b84f4))
* **fi-core:** keep session and user context on spans and export identity as set ([c46646c](https://github.com/future-agi/traceAI/commit/c46646c74e003e6e0a743bb095887e9748ce8863))
</details>

<details><summary>npm-traceai-pinecone: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-pinecone-v0.1.1...npm-traceai-pinecone-v0.1.2) (2027-01-01)


### Bug Fixes

* **pinecone:** restore TypeScript instrumentation lifecycle ([#431](https://github.com/future-agi/traceAI/issues/431)) ([b4c61d7](https://github.com/future-agi/traceAI/commit/b4c61d73294e8c551a9fa2b32ef0672dd593c29c))
</details>

<details><summary>npm-traceai-fi-instrumentation-pipecat: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-fi-instrumentation-pipecat-v0.1.2...npm-traceai-fi-instrumentation-pipecat-v0.1.3) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-portkey: 0.1.3</summary>

## [0.1.3](https://github.com/future-agi/traceAI/compare/npm-traceai-portkey-v0.1.2...npm-traceai-portkey-v0.1.3) (2027-01-01)


### Features

* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **portkey:** accept an ES module namespace in manuallyInstrument ([bcdd976](https://github.com/future-agi/traceAI/commit/bcdd9765c55b5051e39d34df3ca886b2efc60c95))
* **portkey:** accept an ES module namespace in manuallyInstrument ([fa04868](https://github.com/future-agi/traceAI/commit/fa0486837462abe6d2cbde9690e0d9fbff33d9c3))
* **portkey:** record a call's own request once in the zero-code agent ([6598141](https://github.com/future-agi/traceAI/commit/65981416dccae3cc559bce45dd3f73f486165a76))
* **typescript:** deliver every stream chunk in the Together, Groq and Portkey packages ([0651ca1](https://github.com/future-agi/traceAI/commit/0651ca16beef8ef34062f939cd5a29f60ac437cc))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))


### Performance Improvements

* **typescript:** write the attributes of a stream once, when it ends ([fc5b85f](https://github.com/future-agi/traceAI/commit/fc5b85fc978d231abaa19d06a3063a36670b2a40))
* **typescript:** write the attributes of a stream once, when it ends ([da20ee4](https://github.com/future-agi/traceAI/commit/da20ee471617fd0d6d39cd9cb49bd0d9b914b744))
</details>

<details><summary>npm-traceai-qdrant: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-qdrant-v0.1.1...npm-traceai-qdrant-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **qdrant:** restore reversible client instrumentation ([#421](https://github.com/future-agi/traceAI/issues/421)) ([19bc6e2](https://github.com/future-agi/traceAI/commit/19bc6e29db6b64723b182148ca5d7fb5808af67a))
</details>

<details><summary>npm-traceai-redis: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/npm-traceai-redis-v0.1.3...npm-traceai-redis-v0.1.4) (2027-01-01)


### Features

* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* **redis:** add a vectorOnly option that traces only vector operations ([6b543e1](https://github.com/future-agi/traceAI/commit/6b543e1d499e8bbb663b1e886e4752e5b048c899))
* **redis:** read vectorOnly through the Redis config type so the package builds ([6294df9](https://github.com/future-agi/traceAI/commit/6294df9134095a2fc8e9276f35663faae91160a4))
* **redis:** vectorOnly traces VECTOR_RANGE searches and ignores the word knn in text ([814caf9](https://github.com/future-agi/traceAI/commit/814caf99076a86e08f21f09a33b3a4753508aa35))
</details>

<details><summary>npm-traceai-sagemaker: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-sagemaker-v0.1.0...npm-traceai-sagemaker-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
</details>

<details><summary>npm-traceai-strands: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/npm-traceai-strands-v0.1.3...npm-traceai-strands-v0.1.4) (2027-01-01)


### Bug Fixes

* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-together: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-together-v0.1.1...npm-traceai-together-v0.1.2) (2027-01-01)


### Bug Fixes

* **auto,ollama,together,mcp:** keep existing setups working after an update ([7053d8f](https://github.com/future-agi/traceAI/commit/7053d8f57bfb09e281eacff37ee98e645265377d))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **ollama,together,mcp:** install next to the SDK releases the published packages accept ([f511aab](https://github.com/future-agi/traceAI/commit/f511aabe815a7b7458a02657ef3bf42c2fb35f5a))
* **together:** trace real together-ai resources instead of absent prototype guards ([#442](https://github.com/future-agi/traceAI/issues/442)) ([38f5272](https://github.com/future-agi/traceAI/commit/38f5272c2f5293f2174ba11360c6dd2fdf8d7a5c))
* **typescript:** deliver every stream chunk in the Together, Groq and Portkey packages ([0651ca1](https://github.com/future-agi/traceAI/commit/0651ca16beef8ef34062f939cd5a29f60ac437cc))
* **typescript:** hide settings cover raw payloads, key families and whole-response output ([534a268](https://github.com/future-agi/traceAI/commit/534a2689cb4e61dfc25f5ae98205ffa22c00294a))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))


### Performance Improvements

* **typescript:** write the attributes of a stream once, when it ends ([fc5b85f](https://github.com/future-agi/traceAI/commit/fc5b85fc978d231abaa19d06a3063a36670b2a40))
* **typescript:** write the attributes of a stream once, when it ends ([da20ee4](https://github.com/future-agi/traceAI/commit/da20ee471617fd0d6d39cd9cb49bd0d9b914b744))
</details>

<details><summary>npm-traceai-typesafe: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-typesafe-v0.1.0...npm-traceai-typesafe-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
</details>

<details><summary>npm-traceai-vercel: 0.1.7</summary>

## [0.1.7](https://github.com/future-agi/traceAI/compare/npm-traceai-vercel-v0.1.6...npm-traceai-vercel-v0.1.7) (2027-01-01)


### Features

* keep the address of an MCP server readable in the span ([350a82a](https://github.com/future-agi/traceAI/commit/350a82a48ed1c83d6c8c86ea263f49b82b3f9aae))
* one rule for remote MCP servers in recorded requests ([2e6f576](https://github.com/future-agi/traceAI/commit/2e6f576b0b00fa3b2f3e506c4ff6dde685c83d95))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** send every span when many end at the same moment ([d5c7619](https://github.com/future-agi/traceAI/commit/d5c76197eb65defe378ea25efbb2e2de0e655c88))
* **fi-core:** send every span when many end at the same moment ([3349689](https://github.com/future-agi/traceAI/commit/33496891ee72c1f51d9007d61d9e86614dbfc3df))
* **typescript:** record more kinds of MCP tools by the same rule ([242ba99](https://github.com/future-agi/traceAI/commit/242ba9903f3eb0749c4332daf0da53c8998069ed))
* **vercel:** normalize native Eve destinations with private export ([#369](https://github.com/future-agi/traceAI/issues/369)) ([abc5c13](https://github.com/future-agi/traceAI/commit/abc5c13bab8e566793e7f029766b77aeb6221f91))
</details>

<details><summary>npm-traceai-fi-instrumentation-vertexai: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-fi-instrumentation-vertexai-v0.1.1...npm-traceai-fi-instrumentation-vertexai-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **vertexai:** cut long messages next to an emoji, not through it ([d962dee](https://github.com/future-agi/traceAI/commit/d962deedfbe0bc697e5970f9ca025eda9f55f6da))
* **vertexai:** cut long messages next to an emoji, not through it ([38bd04a](https://github.com/future-agi/traceAI/commit/38bd04af5e99f6902542e66c66ebcc7443a03181))
* **vertexai:** keep function data and schemas with members named like media ([96245f7](https://github.com/future-agi/traceAI/commit/96245f793967d4f00e8651a4f706e92fa74bca4f))
* **vertexai:** name audio, PDF and video data in the plain request as before ([544c553](https://github.com/future-agi/traceAI/commit/544c5538e0f19e6f8e5293bc823f8cc5df2b0db7))
* **vertexai:** record the plain request and answer next to the messages ([925f1d3](https://github.com/future-agi/traceAI/commit/925f1d36997fea6370bc335d1520027bea6dfe63))
* **vertexai:** record the plain request and answer next to the messages ([e6b81d8](https://github.com/future-agi/traceAI/commit/e6b81d80af1b60e54b5aabfe345d43fa14dcfae5))
* **vertexai:** record the reason of a failure, the raw request and response and whole messages again ([ebeb51f](https://github.com/future-agi/traceAI/commit/ebeb51fe360ecbd9aa4220d56dcdb8020f940b7d))
* **vertexai:** record the reason of a failure, the raw request and response and whole messages again ([d913be6](https://github.com/future-agi/traceAI/commit/d913be66a823317a9df2e086370694f46a8ff4a0))
* **vertexai:** repair TypeScript generation and stream tracing ([#519](https://github.com/future-agi/traceAI/issues/519)) ([a0c5965](https://github.com/future-agi/traceAI/commit/a0c5965cc2792eca983b7ae06d7b69f503713314))
* **vertexai:** show media in input.value with the published text ([2233cff](https://github.com/future-agi/traceAI/commit/2233cffb4a5856706a65610106c80bcd766837d3))
</details>

<details><summary>npm-traceai-vllm: 0.1.4</summary>

## [0.1.4](https://github.com/future-agi/traceAI/compare/npm-traceai-vllm-v0.1.3...npm-traceai-vllm-v0.1.4) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **openai,vllm,deepseek,xai:** keep recording from changing a stream ([f563972](https://github.com/future-agi/traceAI/commit/f563972d1d719671b8091077b8b7630322baa1c3))
* **openai:** trace streamed chat completions on current openai SDK releases ([416033d](https://github.com/future-agi/traceAI/commit/416033d110a65d96d6a44ad185a0b0d458240b75))
* **openai:** trace streamed chat completions on current openai SDK releases ([bfc4850](https://github.com/future-agi/traceAI/commit/bfc485072f56026e9ad7b049f85f22fbf0566ec7))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-voltagent: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-voltagent-v0.1.1...npm-traceai-voltagent-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** forceFlush() waits only for the spans that ended before it ([1c4637a](https://github.com/future-agi/traceAI/commit/1c4637a58e58bb2d1ce8379997531a3910aef72e))
* **fi-core:** send every span when many end at the same moment ([d5c7619](https://github.com/future-agi/traceAI/commit/d5c76197eb65defe378ea25efbb2e2de0e655c88))
* **fi-core:** send every span when many end at the same moment ([3349689](https://github.com/future-agi/traceAI/commit/33496891ee72c1f51d9007d61d9e86614dbfc3df))
* **voltagent:** verify native OTLP traces and document AI SDK peer limit ([#472](https://github.com/future-agi/traceAI/issues/472)) ([94eebe1](https://github.com/future-agi/traceAI/commit/94eebe12700c08c4fe496f0fb192ee687d23d3c3))
</details>

<details><summary>npm-traceai-xai: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-xai-v0.1.1...npm-traceai-xai-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **openai,vllm,deepseek,xai:** keep recording from changing a stream ([f563972](https://github.com/future-agi/traceAI/commit/f563972d1d719671b8091077b8b7630322baa1c3))
* **openai:** trace streamed chat completions on current openai SDK releases ([416033d](https://github.com/future-agi/traceAI/commit/416033d110a65d96d6a44ad185a0b0d458240b75))
* **openai:** trace streamed chat completions on current openai SDK releases ([bfc4850](https://github.com/future-agi/traceAI/commit/bfc485072f56026e9ad7b049f85f22fbf0566ec7))
* **typescript:** tracing never changes the result of a chat call ([9f2dd78](https://github.com/future-agi/traceAI/commit/9f2dd780ba58d2ff1bc7aae0b90d98902175c3de))
* **typescript:** tracing never changes the result of a chat call ([fb75bf0](https://github.com/future-agi/traceAI/commit/fb75bf0ca25c150c83789a4521ea2b28bf22c993))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
* **xai:** trace OpenAI SDK v4-v7 resource calls ([#474](https://github.com/future-agi/traceAI/issues/474)) ([7079f36](https://github.com/future-agi/traceAI/commit/7079f36bfe020a1c10958c34c9f160e4302b434c))
</details>

<details><summary>java: 1.5.0</summary>

## [1.5.0](https://github.com/future-agi/traceAI/compare/java-v1.4.1...java-v1.5.0) (2027-01-01)


### Features

* **java-anthropic:** record server-tool billing counts on native spans ([#954](https://github.com/future-agi/traceAI/issues/954)) ([d7496ed](https://github.com/future-agi/traceAI/commit/d7496ed6c46e46345bc88624f327b943708f64b8))
* **java-core:** replace configured provider keys in error text and exported spans ([2439499](https://github.com/future-agi/traceAI/commit/24394993cfc9d78704a838722f20f7b46762a12d))
* **java-core:** use the shared collector address rule for Google ADK telemetry ([8c9b925](https://github.com/future-agi/traceAI/commit/8c9b9258452fd7cb7bcba12e712cd5980fec61bb))
* **java:** add contact-consistent sampler, bucket processor, and dual-exporter filter ([#960](https://github.com/future-agi/traceAI/issues/960)) ([c8cbcdf](https://github.com/future-agi/traceAI/commit/c8cbcdfd5bc7f3a91af9e5b4bb4aff11fd09914d))
* **javaagent:** servlet doctor status follows the agent state ([#817](https://github.com/future-agi/traceAI/issues/817)) ([274b6f8](https://github.com/future-agi/traceAI/commit/274b6f85494f8834da9df2f36be1fdb379cf2e72))
* **javaagent:** trace Google ADK for Java with no code ([92fcacf](https://github.com/future-agi/traceAI/commit/92fcacfd1c381c983ad044e4bab7996e0109a0ad))
* **java:** execute_tool spans for LangChain4j and Spring AI tools ([038ce88](https://github.com/future-agi/traceAI/commit/038ce88de46c7191483639e34e48fb01cb69d2c2))
* **java:** execute_tool spans for LangChain4j tool executors and Spring AI tool callbacks ([79043e9](https://github.com/future-agi/traceAI/commit/79043e9df20785d9231d08e54791a01ed8f281e2))
* **java:** replace credentials in Google ADK and Koog content ([a4d7e11](https://github.com/future-agi/traceAI/commit/a4d7e11d2e9dc1de30cf1d2f4b07cf0bcf76fe79))
* **java:** replace credentials in Google ADK and Koog content ([1ab8113](https://github.com/future-agi/traceAI/commit/1ab8113c06b1dec8f7eece12214ba2a6099c1144))
* **java:** send Future AGI keys only over a checked transport and replace known secrets at export ([8f1b7c8](https://github.com/future-agi/traceAI/commit/8f1b7c84326089b167529d7ba7d4671a71d3c850))
* **java:** send traces to FI_TRACES_URL when it is set ([62a68f4](https://github.com/future-agi/traceAI/commit/62a68f47c77730d7dac1d22f1059cfcbc2483f6f))
* **java:** send traces to FI_TRACES_URL when it is set ([06cd508](https://github.com/future-agi/traceAI/commit/06cd5086fba1a43b86b945dc6c022ae3c0a59400))
* **java:** trace annotated application methods (@Agent, @Chain, @LLM, @Tool, @Span) ([0a714fe](https://github.com/future-agi/traceAI/commit/0a714fe7541f6d30fbd267121f968e8f98cf876b))
* **java:** trace annotated application methods as typed spans ([2e894ea](https://github.com/future-agi/traceAI/commit/2e894eadb03695fca52e60f48e31f9d0d3554d6c))
* **java:** trace Google ADK for Java with no code ([37ba978](https://github.com/future-agi/traceAI/commit/37ba978be827d91faf6cd467fa71aec9141e4a2a))
* **java:** traceai-java-google-adk with TracedLlm, TracedTool and the ADK attribute mapping ([d22aefd](https://github.com/future-agi/traceAI/commit/d22aefd3c18d98f61d6373cda08f1070f7773aa0))
* **privacy:** hide overlapping registered values and escaped spellings in every runtime ([0e7d0cd](https://github.com/future-agi/traceAI/commit/0e7d0cd597e845143aa575dbd0f48897568240b8))
* **privacy:** record source positions through URL rewrites across all six runtimes ([#956](https://github.com/future-agi/traceAI/issues/956)) ([a1277f3](https://github.com/future-agi/traceAI/commit/a1277f328271467a4c6366b126f63e0498f7051a))
* **python:** one shared attachment manager in the auto module (traceai) ([#692](https://github.com/future-agi/traceAI/issues/692)) ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **python:** one shared attachment manager in the auto module (traceai). ([cc9a2a7](https://github.com/future-agi/traceAI/commit/cc9a2a7522680c458ba43ee0a1aa9d4ae03f9968))
* **spring-boot-starter:** document standalone starter migration and declare traceai-spring-ai in spring-ai-example ([#947](https://github.com/future-agi/traceAI/issues/947)) ([907ded3](https://github.com/future-agi/traceAI/commit/907ded3ff54c2247c8c67667b72bcb7b48154449))


### Bug Fixes

* **azure-openai:** enforce privacy, token capture, and tool span parity ([#927](https://github.com/future-agi/traceAI/issues/927)) ([6a9582b](https://github.com/future-agi/traceAI/commit/6a9582bfc7e859dbd99bb28683f7f424d8525a6d))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **cohere-java:** trace typed v2 operations and chat stream lifecycles ([#347](https://github.com/future-agi/traceAI/issues/347)) ([fde01c0](https://github.com/future-agi/traceAI/commit/fde01c07f0783df5aa75b705cdd5b142fa66a7a3))
* **genkit:** enforce error and content privacy on native spans ([#898](https://github.com/future-agi/traceAI/issues/898)) ([54bec59](https://github.com/future-agi/traceAI/commit/54bec590c9248bb19a9b2530dcf47bb105fdaffb))
* **google-adk:** only TracedLlm writes on its span ([dd58b00](https://github.com/future-agi/traceAI/commit/dd58b00f62a858a88793e2b727af7eb4d08b3764))
* **google-genai-java:** trace configured async and streaming operations ([#929](https://github.com/future-agi/traceAI/issues/929)) ([aa94a45](https://github.com/future-agi/traceAI/commit/aa94a45f2c12fa1ef99d18bbfa52755009e1934a))
* **java-core:** add native Google ADK telemetry mapping and content filtering ([#936](https://github.com/future-agi/traceAI/issues/936)) ([725e6b3](https://github.com/future-agi/traceAI/commit/725e6b3b23538ef071fee09bd15eb399950ed9e4))
* **java-core:** apply credential replacement to recorded error text ([d1a1017](https://github.com/future-agi/traceAI/commit/d1a10173dcf5cb455ba2e148fd46c7fad4aa4f6d))
* **java-core:** follow a redirect on the same host ([5ecf1bd](https://github.com/future-agi/traceAI/commit/5ecf1bd51b88f2c7d5bb3e00e0dcbb09e8515d96))
* **java-core:** follow a redirect on the same host ([3964dc3](https://github.com/future-agi/traceAI/commit/3964dc32402fad0d928f2581319af60a89d1521d))
* **java-core:** give the reason of the last try when the shutdown does not wait ([14ca2ec](https://github.com/future-agi/traceAI/commit/14ca2ec617ba166389612018af37a1aaa478cf1e))
* **java-core:** keep or drop whole traces in contact sampling ([e44cb8c](https://github.com/future-agi/traceAI/commit/e44cb8ce2d41626c271cd9422086854194a6365f))
* **java-core:** keep or drop whole traces in contact sampling ([aedfb1b](https://github.com/future-agi/traceAI/commit/aedfb1b8a70681fb68b1db8c286b94835a280c6a))
* **java-core:** look at the parent span only in the two contact span processors ([0f7d1c9](https://github.com/future-agi/traceAI/commit/0f7d1c9ff964b986e757c47867d4fcfbc8485520))
* **java-core:** maintain native Embabel routing and privacy ([#943](https://github.com/future-agi/traceAI/issues/943)) ([976a499](https://github.com/future-agi/traceAI/commit/976a499c336067bff79471cbcbc42913286d7119))
* **java-core:** say why an export failed ([90be780](https://github.com/future-agi/traceAI/commit/90be780c8943b83f3ca524f32a5ad04e88c9d58d))
* **java-core:** say why an export failed ([4b15ed0](https://github.com/future-agi/traceAI/commit/4b15ed0b4b2a53f5a52cf8cceedffa1c78216d4b))
* **java-core:** send a batch again after a short outage ([a60755c](https://github.com/future-agi/traceAI/commit/a60755c5964d4771574619f031d62452fbff40f5))
* **java-core:** send a batch again after a short outage ([2db69d6](https://github.com/future-agi/traceAI/commit/2db69d6f50ea2b9e0dcc07d40d4e54ee86d17cea))
* **java-core:** send to another collector with the API key alone ([665980d](https://github.com/future-agi/traceAI/commit/665980d1f9cd2c618653b756c9e49fa3ce525ebf))
* **java-core:** send to another collector with the API key alone ([6e4356b](https://github.com/future-agi/traceAI/commit/6e4356ba7415a0494a080658be19e20edb069891))
* **java-core:** show the message of the collector and a missing answer ([7e26954](https://github.com/future-agi/traceAI/commit/7e26954871b64b03ebd02510aa7bc7dfd39882af))
* **java-core:** show the start of a long message of the collector ([349dad8](https://github.com/future-agi/traceAI/commit/349dad8e6618224fce0e480131e02c43f5a897cb))
* **java-core:** use the FI_TRACES_URL rule with the API key alone too ([bf06280](https://github.com/future-agi/traceAI/commit/bf0628041793269e29fc5a6f32d8f15a01ef394c))
* **java-core:** word the line about a request that was still running ([13f0f25](https://github.com/future-agi/traceAI/commit/13f0f25f85ba0b7e9bf05921425889eec941bebb))
* **java-core:** write a timeout without the steps below it ([90d8123](https://github.com/future-agi/traceAI/commit/90d812313cc362bec0211c676f880a5942a77ade))
* **java-google-adk:** the message settings cover the arguments and the result of a tool ([1e7904f](https://github.com/future-agi/traceAI/commit/1e7904f82bcc77e9757fb181b5847ffbb8469c70))
* **java-koog:** apply credential replacement to exported error text ([23275b1](https://github.com/future-agi/traceAI/commit/23275b17278a62d0d90468079404522bec8075b2))
* **java-koog:** queue ended spans safely across threads ([8c4d600](https://github.com/future-agi/traceAI/commit/8c4d6004f73217684ab5817bb30bfcd6a5b3e6c7))
* **java-koog:** queue ended spans safely across threads ([d97f104](https://github.com/future-agi/traceAI/commit/d97f1044afa7dad75164f3464249ecfcd93f64c7))
* **java-koog:** wait for a running export and always close the exporter on shutdown ([404754d](https://github.com/future-agi/traceAI/commit/404754d4c5faea3febe3927d6031e6083afef287))
* **java-pinecone:** send a map with other keys than text as its text ([21e005a](https://github.com/future-agi/traceAI/commit/21e005af7d5c8748967946ca0b27afeb5f8bc166))
* **java-spring-boot-starter:** FI_HIDE_* variables apply when the property is not set ([d145913](https://github.com/future-agi/traceAI/commit/d145913c77ee04a2579d1f5db58c3718fb96a41c))
* **java:** a refused transport with failure off creates no exporter and reads no environment; a send ends before its result completes; agent opt-in forms match core ([4f5f2f6](https://github.com/future-agi/traceAI/commit/4f5f2f60461967ccbd9ca08dee9f1febeb0c0f29))
* **java:** accept the full collector address in FI_TRACES_URL ([8fa1025](https://github.com/future-agi/traceAI/commit/8fa10255693ff0c9d0d3c6d550d79a4300b0a14e))
* **javaagent:** a closing agent also sends the spans of futures that a shutdown hook completes one by one ([1ae486b](https://github.com/future-agi/traceAI/commit/1ae486b4bde69d856722633767ded3998b112113))
* **javaagent:** a flush while the agent closes ends with the close ([6ce161b](https://github.com/future-agi/traceAI/commit/6ce161b5d03d070391ecaba89bbca219e1ab887a))
* **javaagent:** a flush while the agent closes ends with the close ([f5f4f70](https://github.com/future-agi/traceAI/commit/f5f4f70459aac0c0f1cfb7457eae6625f62f5884))
* **javaagent:** ADK tool arguments and results use the pair rule ([b4b3db3](https://github.com/future-agi/traceAI/commit/b4b3db375c980970fed1b5b263213bd2a6136281))
* **javaagent:** bundle the traces address helper in the agent jar ([1bc41d7](https://github.com/future-agi/traceAI/commit/1bc41d72be4306e38828d16243b5437a14c15f80))
* **javaagent:** credential fields of a Google ADK request are remembered ([dabdbc7](https://github.com/future-agi/traceAI/commit/dabdbc73bf1b995658f553798733d5e84772182f))
* **javaagent:** each try of a repeated OkHttp call keeps the context of the call ([71703ba](https://github.com/future-agi/traceAI/commit/71703baf12b6337027bd62424f86356f4c251380))
* **javaagent:** file paths stay as they are ([771d0da](https://github.com/future-agi/traceAI/commit/771d0da538d35b2e1349fa412484460fb84079a6))
* **javaagent:** keep only text in the system properties ([4646435](https://github.com/future-agi/traceAI/commit/46464350109a061263c0f0ae60c4be7ff39fceca))
* **javaagent:** keep only text in the system properties ([e869cd6](https://github.com/future-agi/traceAI/commit/e869cd6a52ad8a87da0bba825f7bfc306f407888))
* **javaagent:** name the setting that refuses http, show host names with an underscore ([6eac506](https://github.com/future-agi/traceAI/commit/6eac506b7bc1c692255af48cf42640903cfd5d22))
* **javaagent:** read each user-information word once per pass (dev CI heal) ([#893](https://github.com/future-agi/traceAI/issues/893)) ([a8326ef](https://github.com/future-agi/traceAI/commit/a8326ef1328a20d01d31107796accf9c7c2e85d9))
* **javaagent:** send the spans of futures that a shutdown hook completes ([699a805](https://github.com/future-agi/traceAI/commit/699a8052f542948d3937df329fbbd89e7164072a))
* **javaagent:** the end of the program waits for the span of a completed future ([08af6cf](https://github.com/future-agi/traceAI/commit/08af6cf7652d1f5cdd3d462319be13d92f785ea2))
* **javaagent:** the request of a refused ADK call belongs to its own span ([726885d](https://github.com/future-agi/traceAI/commit/726885d3462578943520d3fe2a9d35e83c1be5cd))
* **javaagent:** the span of a refused Google ADK call has its request ([b5671ed](https://github.com/future-agi/traceAI/commit/b5671ed2e68cecb5241ce3806b7762aee4f2144c))
* **javaagent:** the span of a refused Google ADK call has its request ([80a18f2](https://github.com/future-agi/traceAI/commit/80a18f27ce1475c392f42768bac69b1bd560dd5a))
* **javaagent:** tool spans and ADK errors use the pair rule ([2a9fdc3](https://github.com/future-agi/traceAI/commit/2a9fdc3f31d49764f71dc5867d61ebc02bd26b93))
* **javaagent:** user information of every address in a text is replaced first ([da60b30](https://github.com/future-agi/traceAI/commit/da60b30d24bff1efdde7a4fbbef2771f805500a8))
* **java:** ambient OTLP key headers and zone literals are refused, exporters report flush and shutdown honestly, the agent checks its target at startup, the starter gains the opt-in and a failure mode ([b5a8b24](https://github.com/future-agi/traceAI/commit/b5a8b24c14eb1b7e823acc92048dc24d3428e305))
* **java:** application objects are type placeholders, credential pairs in strings are redacted to the end of the pair, the read window reads on after a large shrink, Mono and Flux are wrapped only on an exact declared type ([1670283](https://github.com/future-agi/traceAI/commit/1670283804c163c6449c4d569030e55881107dee))
* **java:** apply credential replacement to recorded error text ([8d5c93b](https://github.com/future-agi/traceAI/commit/8d5c93b01c469fe486207d7337a8b667a0b521f2))
* **java:** bounded user-information and JSON-name scans, map keys shown only for known JDK value types, the tail guard uses the shape reach ([d01a447](https://github.com/future-agi/traceAI/commit/d01a4475385ed7ddb035424e4b21297f38a5296a))
* **java:** bounded walker for annotated-method arguments and results, cancelled reactive spans, default methods, class-loader fallback, inner application span as parent ([05f786e](https://github.com/future-agi/traceAI/commit/05f786e1fda53bd507f15c8669de81170bfa9695))
* **java:** escaped surrogate pairs are replaced as one unit, a trailing backslash keeps the whole marker, backslash runs are scanned once, exact sealCut and oversized-value docs ([92b143f](https://github.com/future-agi/traceAI/commit/92b143f3f1923c4fbcda863877f46c96cddb04f5))
* **java:** execute_tool recognises Spring AI's open tool-calling observation, traces every recursion level, and skips wrapper subclasses ([279ba48](https://github.com/future-agi/traceAI/commit/279ba48e70a062640eb75cc3573bd1a48ce1e771))
* **java:** execute_tool spans no longer double the library wrappers, Spring AI native tool spans or recursive calls ([df2d267](https://github.com/future-agi/traceAI/commit/df2d267a8afe55701a3a97a1262f48a6cd420b72))
* **java:** flags with any blank run or a quoted word, single-quoted names, passwords holding a slash in user information ([aeaab49](https://github.com/future-agi/traceAI/commit/aeaab49c28c0ab80a97a158a6915b9702bdab725))
* **java:** follow ended parents with every contact sampling setting ([a9e325d](https://github.com/future-agi/traceAI/commit/a9e325db87117773b6a7801c78067bd8265f752a))
* **java:** Google ADK  hidden error details for failed model and tool calls, Gemini client traced once, opt-in skip of wrapped calls ([6bd14d4](https://github.com/future-agi/traceAI/commit/6bd14d4a5b751232c94d3ae24ef88192e80ce387))
* **java:** keep every message next to large tool calls, hide every kind of call ([c963a30](https://github.com/future-agi/traceAI/commit/c963a305c0e47b54917f2b1c05ae0bada59256e9))
* **java:** keep the errors, lists and filters that callers of the wrappers use ([e993ad7](https://github.com/future-agi/traceAI/commit/e993ad7807562f70fd90fb7be275e9df3ecf57e9))
* **java:** keep the errors, lists and filters that callers of the wrappers use ([3d2abef](https://github.com/future-agi/traceAI/commit/3d2abeffbe35f5f10f3759e02d37a473f2cc3238))
* **java:** keep tracing when the OTLP header variables are set for another tool ([ba168a6](https://github.com/future-agi/traceAI/commit/ba168a6eecd9e768fcd9f450f6b5977fdfc6d69e))
* **java:** leave request fields that can hold credentials out of recorded requests ([509edb9](https://github.com/future-agi/traceAI/commit/509edb9c42d2dfd94188bd6433d43dcaa5604f00))
* **java:** Negotiate, NTLM and Digest values are credential shapes with no name in front of them ([d6652c5](https://github.com/future-agi/traceAI/commit/d6652c5bf588aeef86a30cba8f0c5470ddace7f0))
* **java:** plain HTTP/1.1 and any user information for http collectors ([bb414c0](https://github.com/future-agi/traceAI/commit/bb414c010f66c01578df74ba5a7661accdc53cfc))
* **java:** record the arguments of tool calls at the top of a response ([a57ee0c](https://github.com/future-agi/traceAI/commit/a57ee0ce4ba9f79b6d916f594283bf81b1bfac55))
* **java:** record tool calls, message roles and embedding models ([c6d1135](https://github.com/future-agi/traceAI/commit/c6d11351a0ed763b2b7041b4fd848ad3a96814b6))
* **java:** redact every argument except null, booleans and enum constants when parameter names are absent ([7f99a5a](https://github.com/future-agi/traceAI/commit/7f99a5af6290ba3429eb02257fae433261456301))
* **java:** redact text arguments when parameter names are absent, and export guarded exception messages ([3704a47](https://github.com/future-agi/traceAI/commit/3704a47673a070b5747dc9df681d8fdc4a7aab4a))
* **java:** replaced regions never split a JSON escape, caps stay within the limit, one snapshot per sealed field ([958e069](https://github.com/future-agi/traceAI/commit/958e0699d1db64fd18086097c43f5fe6bfbc87a1))
* **java:** scan the JWT value shape in linear time, skipping the rest of a run a failed start has read ([4b06015](https://github.com/future-agi/traceAI/commit/4b060155337ce48b8457aff6c29a7af153038576))
* **java:** send a batch again when the collector closed the kept connection ([9be6ecf](https://github.com/future-agi/traceAI/commit/9be6ecf3dc6913dc81a1de0190d298051d9f8f13))
* **java:** send the spans of a project whose name is not plain ASCII ([739a29f](https://github.com/future-agi/traceAI/commit/739a29fbafeddf90cb11d7b01b613f2c0f60f201))
* **java:** send the spans of a project whose name is not plain ASCII ([2b5f8b7](https://github.com/future-agi/traceAI/commit/2b5f8b79841f42cafbf6a1ad76abeeefe8a45079))
* **java:** send to self-hosted http collectors as published versions do ([64a31f3](https://github.com/future-agi/traceAI/commit/64a31f3b2246683c91475035143f8198ac491e67))
* **java:** send to self-hosted http collectors as published versions do ([820ec3b](https://github.com/future-agi/traceAI/commit/820ec3b3fb3e489f2c5c54d8c6fd652cc5070d3d))
* **java:** shapes before the pair rule on every string path, one bounded read, one credential vocabulary for names, map keys and JSON, list headers, flags, bracket names and user information ([dd259fd](https://github.com/future-agi/traceAI/commit/dd259fdaf03fb72711f959b93228c27e3c88796e))
* **java:** show a marker for request values that can hold credentials, only in the wrappers ([7a871cf](https://github.com/future-agi/traceAI/commit/7a871cf53a7eade350b61ce49ccd84bb5d73c607))
* **java:** span-less requests fail open, bounded iteration, enums and UUIDs keep their values, failed output withheld everywhere, serialization never fails the call ([74f22d9](https://github.com/future-agi/traceAI/commit/74f22d9086feb5c571b0e13ffbda9991bc35c824))
* **java:** start with Spring Boot 3.5 and Micrometer's OpenTelemetry bridge ([19fb24a](https://github.com/future-agi/traceAI/commit/19fb24a240c740a634846d9004360da4f32f4382))
* **java:** start with Spring Boot 3.5 and Micrometer's OpenTelemetry bridge ([7cd79c9](https://github.com/future-agi/traceAI/commit/7cd79c9e789335aff45fe284670f761b2b4f8c6c))
* **java:** the agent does not register a global OpenTelemetry ([8ede03d](https://github.com/future-agi/traceAI/commit/8ede03dac5f01995ad6be913149cddf2324f2e33))
* **java:** the agent keeps its OpenTelemetry SDK private and registers no global ([cb80c3a](https://github.com/future-agi/traceAI/commit/cb80c3a3cc1f35b7dde1a1bf303fbc2fed9afa04))
* **java:** the agent records a tool call unless Spring AI's tool observation has a tracing span ([7cb3925](https://github.com/future-agi/traceAI/commit/7cb392548733d338e941ca894775e04a8764902a))
* **java:** tool and ADK wrappers record an error as its type and message ([4471aeb](https://github.com/future-agi/traceAI/commit/4471aeb4184e61cb72e200487d0300cb04996830))
* **java:** tool and ADK wrappers record an error as its type and message ([789ccf8](https://github.com/future-agi/traceAI/commit/789ccf8739853ece4f95919ee89598b9f46888f9))
* **java:** tool calls never cost a message its place ([1fa9ee9](https://github.com/future-agi/traceAI/commit/1fa9ee96e64aded77aa957cad7a244fd83eb3a69))
* **java:** trace streams that are left early and streaming LangChain4j calls ([85458b8](https://github.com/future-agi/traceAI/commit/85458b88efc99e7250f60385b603955e71aa5d44))
* **java:** trace streams that are left early and streaming LangChain4j calls ([889a524](https://github.com/future-agi/traceAI/commit/889a524ccd4209dd0fe32c973d84bf7ba378034a))
* **java:** use only values that look like a key from the key variables ([07ec227](https://github.com/future-agi/traceAI/commit/07ec227055787a123c56a140f694d7ea762ad84e))
* **koog:** package native telemetry privacy and lifecycle ([#888](https://github.com/future-agi/traceAI/issues/888)) ([9476359](https://github.com/future-agi/traceAI/commit/9476359d23f901f99b29c1f4cb07f30de96c3cc2))
* **langchain4j:** preserve legacy tools and use official model listeners ([#939](https://github.com/future-agi/traceAI/issues/939)) ([409c143](https://github.com/future-agi/traceAI/commit/409c143f52ec3b2e7bfeda94625396b2be724b6e))
* **milvus-java:** preserve SDK behavior across vector operations ([#404](https://github.com/future-agi/traceAI/issues/404)) ([c659d61](https://github.com/future-agi/traceAI/commit/c659d61fc5d2b4240fa06aecd8c66e46582a376d))
* **openai-java:** preserve streaming HTTP lifecycles and add TracingHttpClient ([#931](https://github.com/future-agi/traceAI/issues/931)) ([06a6b42](https://github.com/future-agi/traceAI/commit/06a6b427e5aed3119b41fc7e472590021564ab46))
* **pgvector:** decode JDBC results without type registration ([#433](https://github.com/future-agi/traceAI/issues/433)) ([72560c0](https://github.com/future-agi/traceAI/commit/72560c0501119e1edfdade8b40677d20fe7335ee))
* **pinecone-java:** preserve native request and response semantics ([#428](https://github.com/future-agi/traceAI/issues/428)) ([2274ef5](https://github.com/future-agi/traceAI/commit/2274ef548b3cd467c09d664e91fe0a94d4f57e1c))
* **privacy:** credential handling inside texts as in java-v1.4.1 ([678176a](https://github.com/future-agi/traceAI/commit/678176a561ec4f37026cf9fb8354f1ad8edec02f))
* **privacy:** credential handling inside texts as in the Java SDK 1.4.1 ([eace9e3](https://github.com/future-agi/traceAI/commit/eace9e3c5353c7a7d79f110ae556967191d17f64))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([607ee0c](https://github.com/future-agi/traceAI/commit/607ee0c7658118db01601772a9d233bec59bbcbc))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([5defddd](https://github.com/future-agi/traceAI/commit/5defddd0dd3531d2e76d47c34075c14875ab8c22))
* **privacy:** end a quoted credential value at its closing quote ([#842](https://github.com/future-agi/traceAI/issues/842)) ([6b5a059](https://github.com/future-agi/traceAI/commit/6b5a059c557039c38aaada30ce6e58dda9737f2e))
* **privacy:** hide credential pairs and registered secrets in exports ([cb04244](https://github.com/future-agi/traceAI/commit/cb04244b435d337b53ba0217b29b98566dae2989))
* **privacy:** hide credential pairs and registered secrets in exports ([83f1d4f](https://github.com/future-agi/traceAI/commit/83f1d4f75349fee74c0a3cd2320b104bcde1f6a9))
* **privacy:** keep short names such as __end__ readable in every zero-code agent ([a258b37](https://github.com/future-agi/traceAI/commit/a258b37b7a91923b39d45274b79a01f2c0266045))
* **privacy:** recognise MP3 data from 64 characters on in every zero-code agent ([babd854](https://github.com/future-agi/traceAI/commit/babd85454c6669f20942f77d9b0827b0850bfbc2))
* **privacy:** redact credential pair values when a registered secret ends at or crosses the separator ([#961](https://github.com/future-agi/traceAI/issues/961)) ([c9c18b7](https://github.com/future-agi/traceAI/commit/c9c18b7eb8d634a01038fefcf364c5ca985acc6e))
* **privacy:** sweep the resource a borrowed exporter reads, and check sweep work is linear ([ce989c1](https://github.com/future-agi/traceAI/commit/ce989c1e59a37ea864e10ae4ab242b44df76b571))
* **qdrant-java:** trace async universal queries through completion ([#418](https://github.com/future-agi/traceAI/issues/418)) ([05ba1df](https://github.com/future-agi/traceAI/commit/05ba1dfee77d98d272c50e149c83a503272c933b))
* **spring-boot-starter:** configure FITracer without Spring AI and reuse Boot OpenTelemetry ([#935](https://github.com/future-agi/traceAI/issues/935)) ([4cb2d47](https://github.com/future-agi/traceAI/commit/4cb2d47445e6fe95139efee5a2704ff33f01678f))
* **spring-boot-starter:** keep the behaviour of the published starter ([695ff1a](https://github.com/future-agi/traceAI/commit/695ff1a55e091664d1eca752765c687c833085c1))
* **vertexai-java:** trace stream completion and iteration errors ([#921](https://github.com/future-agi/traceAI/issues/921)) ([953ba42](https://github.com/future-agi/traceAI/commit/953ba426bfe6742fa03ef784b197e1c7eb8c8539))


### Performance Improvements

* **javaagent:** each exported text is read once for all known values ([39ae27a](https://github.com/future-agi/traceAI/commit/39ae27aa1dde7ddf3c4f90298a14db5eb137b302))
* **javaagent:** each exported text is read once for all known values ([205838a](https://github.com/future-agi/traceAI/commit/205838a4c8d6dc97e81297d4a60b469545f51a22))


### Reverts

* quoted credential value end ([#845](https://github.com/future-agi/traceAI/issues/845)) ([eb8e696](https://github.com/future-agi/traceAI/commit/eb8e696cbe38b4d4260f50faa4397983ce4de8db))


### Documentation

* correct install lines, quick starts and settings ([52f234c](https://github.com/future-agi/traceAI/commit/52f234cfa568d11a06db3984f20425420a80d0ab))
* correct two change logs for the next version ([43af8c2](https://github.com/future-agi/traceAI/commit/43af8c245635680ef5aa66ab05cb3cdae05e5e0f))
* **java-google-adk:** say where a callback after the model's answer can write ([dc8f2a0](https://github.com/future-agi/traceAI/commit/dc8f2a02555792a1ee9aa68e2aace7a5b0e1fde0))
* **java:** a model's own HTTP call inside an annotated model method is covered by the ADK model-call span ([8ff8a45](https://github.com/future-agi/traceAI/commit/8ff8a45f33ec09306393a97109352fae46b872c3))
* **java:** behaviour wording for Spring AI message JSON ([63dd8e0](https://github.com/future-agi/traceAI/commit/63dd8e0a3466a76b61f391031e4873effbc6eae6))
* **java:** changelog entry for the agent's global OpenTelemetry under Unreleased ([c2aef66](https://github.com/future-agi/traceAI/commit/c2aef66593ae20d1d07040060d5ebdc40709bd02))
* **java:** every argument but null, booleans and enum constants is redacted without parameter names; simple class name ([19089ab](https://github.com/future-agi/traceAI/commit/19089ab7645af615c9bd8a14156220b4ba65776a))
* **java:** execute_tool spans for LangChain4j and Spring AI tools ([2f81c94](https://github.com/future-agi/traceAI/commit/2f81c94227c2925c7fea4bbe4545d01e116eee56))
* **java:** key-transport entries under Unreleased ([8ad5aca](https://github.com/future-agi/traceAI/commit/8ad5acacfbd5e8fadec4dad9b11879821915a79b))
* **java:** move the execute_tool tool-span notes to Unreleased and document the wrapper and recursion rules ([b6d6150](https://github.com/future-agi/traceAI/commit/b6d61504ab8a4e6d3d07d703d27b9443e777be1f))
* **java:** name the OTLP header variables first in the key rules ([60a3387](https://github.com/future-agi/traceAI/commit/60a3387be4060727d707888e2de6b800058a6599))
* **java:** nesting of annotated methods and Google ADK spans, and the google-adk allowlist name ([8aba3ed](https://github.com/future-agi/traceAI/commit/8aba3ed852f48f428c496587d3f42a7900449311))
* **java:** parameter names, map keys, exception messages, authorization shapes and the cut guard ([26a3446](https://github.com/future-agi/traceAI/commit/26a3446e1c32e549e39d4b373a5190b9d581473d))
* **java:** place FI_TRACES_URL apart from the http settings ([194dd32](https://github.com/future-agi/traceAI/commit/194dd32e6f9d02ed2994f19571a5b4b2a51590f5))
* **java:** say how the export address and retries work in the next version ([e59f69d](https://github.com/future-agi/traceAI/commit/e59f69d5a159a7b8e24f0078d8489401da7cc597))
* **java:** say that release 1.4.1 has the provider ownership API ([ff1af83](https://github.com/future-agi/traceAI/commit/ff1af83d44fbd59dbc1d28c1026e68d42862539b))
* **java:** say when a trace request is sent a second time ([8facc65](https://github.com/future-agi/traceAI/commit/8facc65f328d46b8204564d849c2ad83d59deb4f))
* **java:** say when FI_TRACES_URL is used ([50412b7](https://github.com/future-agi/traceAI/commit/50412b7b64cbb318051e4438b98677c468cf9407))
* **java:** scan wording in the changelog, drop a stale phrase from the annotation nesting note ([1bb7a34](https://github.com/future-agi/traceAI/commit/1bb7a34d37c8c525770ef2ce11cde44028b0882d))
* **java:** trace your own methods with annotations ([64a99de](https://github.com/future-agi/traceAI/commit/64a99def39b6e582120d571cb907e39354c3543a))
* **java:** what is replaced before a truncation marker, JSON escapes, limits and what is not matched ([213c202](https://github.com/future-agi/traceAI/commit/213c202f9a4f9508a6974983cb3cefec32cd6f4b))
* **java:** what the agent replaces in exported texts ([25c86e7](https://github.com/future-agi/traceAI/commit/25c86e733c76e055e762621d86589d29c6eab356))
* known-secret bounds, minimum length, resource and scope, capture-time caps ([cb32720](https://github.com/future-agi/traceAI/commit/cb32720a5a86e6b40e30f3b3d84bb3348073577b))
* **privacy:** the shared list names the text rule its words belong to ([50dc03e](https://github.com/future-agi/traceAI/commit/50dc03e2c2baf09f8fd8fae60b5638acf03be1d6))
* state release and SDK behaviour directly ([5522224](https://github.com/future-agi/traceAI/commit/5522224174529ffca1107b7053a18363497c1d14))
</details>

<details><summary>go/a2a: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/go/a2a/v0.1.1...go/a2a/v0.1.2) (2027-01-01)


### Features

* **semconv:** add cost, time-to-first-token and coding-agent attributes ([#605](https://github.com/future-agi/traceAI/issues/605)) ([78ae25e](https://github.com/future-agi/traceAI/commit/78ae25ed7f61e278b29b19643b56e63f525a5b27))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>go/anthropic: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/go/anthropic/v0.1.0...go/anthropic/v0.1.1) (2027-01-01)


### Features

* **semconv:** add cost, time-to-first-token and coding-agent attributes ([#605](https://github.com/future-agi/traceAI/issues/605)) ([78ae25e](https://github.com/future-agi/traceAI/commit/78ae25ed7f61e278b29b19643b56e63f525a5b27))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **go/anthropic:** keep names and content next to redacted request settings ([c9c30be](https://github.com/future-agi/traceAI/commit/c9c30bed7bc72049042154ea81734ef9e74e9ae0))
* **go/anthropic:** leave request fields that can hold credentials out of recorded input ([dc21351](https://github.com/future-agi/traceAI/commit/dc213517873fde425a26fcc185aef0382086d278))
* **go/anthropic:** record input without connection settings ([c54ff90](https://github.com/future-agi/traceAI/commit/c54ff90c7ea0d445434af3be51c48589df2e0e73))
* **go:** apply credential replacement to recorded error text ([b396c94](https://github.com/future-agi/traceAI/commit/b396c94b48e625c48f74eb21ef5c8f73bcaba36a))
* **go:** apply credential replacement to recorded OpenAI and Anthropic error text ([ea1358b](https://github.com/future-agi/traceAI/commit/ea1358b5101c284745e0a841c7b548b2d0291799))
</details>

<details><summary>go/auto: 0.2.2</summary>

## [0.2.2](https://github.com/future-agi/traceAI/compare/go/auto/v0.2.0...go/auto/v0.2.2) (2027-01-01)


### Features

* **go-auto:** send traces to FI_TRACES_URL when it is set ([ba2b7e7](https://github.com/future-agi/traceAI/commit/ba2b7e7b0f29b3443e3800421fa9e17ccc6e0200))
* **go-auto:** send traces to FI_TRACES_URL when it is set ([449a3f2](https://github.com/future-agi/traceAI/commit/449a3f21cbd520c797985c1ca0e6d647fe696060))
* **go/auto:** one decision function for FI key transport: TLS for FI hosts, plaintext opt-in, no proxies, no redirects ([f0ef042](https://github.com/future-agi/traceAI/commit/f0ef042d64c069f4f92082eb35e1ae7c6961c78c))
* **go:** Eino blank import  wire-equal masking, per-run dedup, bounded activation and shutdown, release gate ([d0e882c](https://github.com/future-agi/traceAI/commit/d0e882cba848a1dd49158362c1448c475b823899))
* **go:** send Future AGI keys only over a checked transport ([4b65ea3](https://github.com/future-agi/traceAI/commit/4b65ea3f8829cc9ea65558ecdb9efdf4aaa2150d))
* **go:** trace Eino from one blank import ([9cf127a](https://github.com/future-agi/traceAI/commit/9cf127a64ca98415ba00a87c78191eb0defd364f))
* **go:** trace Eino from one blank import through the agent's route ([711e8a9](https://github.com/future-agi/traceAI/commit/711e8a9720ffd2ed627b59561f55b5a7da364ae0))
* **privacy:** hide overlapping registered values and escaped spellings in every runtime ([0e7d0cd](https://github.com/future-agi/traceAI/commit/0e7d0cd597e845143aa575dbd0f48897568240b8))
* **privacy:** record source positions through URL rewrites across all six runtimes ([#956](https://github.com/future-agi/traceAI/issues/956)) ([a1277f3](https://github.com/future-agi/traceAI/commit/a1277f328271467a4c6366b126f63e0498f7051a))


### Bug Fixes

* **auto:** the privacy filter keeps the application running ([873a321](https://github.com/future-agi/traceAI/commit/873a321cabf1727f66020e0904bfc2e224387da4))
* **auto:** the status of a failed result at the attribute limit ([2fa8605](https://github.com/future-agi/traceAI/commit/2fa860593a297d01a15ae08df89f9b38af225ec0))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **genkit:** enforce error and content privacy on native spans ([#898](https://github.com/future-agi/traceAI/issues/898)) ([54bec59](https://github.com/future-agi/traceAI/commit/54bec590c9248bb19a9b2530dcf47bb105fdaffb))
* **go-auto:** bring the fix of go/auto 0.2.1 to dev ([6162501](https://github.com/future-agi/traceAI/commit/6162501cdf6197e29f553702edfe38e09c453235))
* **go-auto:** keep tracing when the OTLP header variables are set for another tool ([1f2bb30](https://github.com/future-agi/traceAI/commit/1f2bb303a5c6109412b60aa43d54412b2517cbbc))
* **go-auto:** keep tracing when the OTLP header variables are set for another tool ([e2c7294](https://github.com/future-agi/traceAI/commit/e2c72947c08f806827c2f1da90eb6fafc3acb8a5))
* **go-auto:** send to self-hosted http collectors as published versions do ([db479b9](https://github.com/future-agi/traceAI/commit/db479b9f3e3e7646aa1f92b956f5cb1d88920ea2))
* **go-auto:** send to self-hosted http collectors as published versions do ([5ba1444](https://github.com/future-agi/traceAI/commit/5ba1444e0b1f490d0761bc034adbf8a72d435be8))
* **go/auto:** accept the full collector address in FI_TRACES_URL ([814e12e](https://github.com/future-agi/traceAI/commit/814e12e6f04adaf745def622fe23697bc8d65707))
* **go/auto:** accept the full collector address in FI_TRACES_URL ([a95f42a](https://github.com/future-agi/traceAI/commit/a95f42a1565a2b8c61dff4925f208bb29c0664bc))
* **go/auto:** ambient OTLP headers carrying keys are refused, the dial-guard refusal names no peer, zone literals are read as written, test hooks are race-safe ([1531140](https://github.com/future-agi/traceAI/commit/15311408dd2a1b9c7a8a054a86925d21ef0214e3))
* **go/auto:** End replays and trims one snapshot; a link is refused after masking; restored event and link attributes are the SDK's first N ([8a875d8](https://github.com/future-agi/traceAI/commit/8a875d8ff9000987ee83e49efcfa251e86f5b4b6))
* **go/auto:** events and links of the Future AGI copy are the ones the SDK kept; a value over the length limit is replaced whole before the cut; the record is bounded ([94c67e6](https://github.com/future-agi/traceAI/commit/94c67e607c0e7de36804542d9964008d36f349f4))
* **go/auto:** events, links and status of a module span are kept raw and replaced with the end-time and export-time snapshots; replace, then cap; one stack trace capture ([fa6ebdd](https://github.com/future-agi/traceAI/commit/fa6ebddd9f15ae7b5f05fec8eece81a03e8f7151))
* **go/auto:** exports stay fast in a process that has seen many tokens ([829dc3f](https://github.com/future-agi/traceAI/commit/829dc3f857df612e127af3d87ce06c22dbc059c2))
* **go/auto:** exports stay fast in a process that has seen many tokens ([68525cc](https://github.com/future-agi/traceAI/commit/68525ccf8f7b705c061167c17503c1cb8df1c8fb))
* **go/auto:** guard the two new read functions like the other ones ([4433a7b](https://github.com/future-agi/traceAI/commit/4433a7b06deecc36832b56e9db0ebe7a7530452e))
* **go/auto:** keep the program running when a module writes a text that cannot be checked ([e9d186d](https://github.com/future-agi/traceAI/commit/e9d186d1d3772b686d69377a794ed42f60827b28))
* **go/auto:** proxies off only for plaintext key sends; https keeps the environment proxy ([85024ba](https://github.com/future-agi/traceAI/commit/85024baff4d330dc6e903f2cb339bfe2892a8077))
* **go/auto:** retriever content follows the content switches; known secrets are replaced in the application's copy at the end of the span and in Future AGI's at export; RecordError like the SDK ([b7c4328](https://github.com/future-agi/traceAI/commit/b7c4328080f3186db59611d8905910f5d7c46825))
* **go/auto:** the look-up stays fast in texts that repeat themselves ([0358b90](https://github.com/future-agi/traceAI/commit/0358b90c29494c447cd350a204685be2e7d3369d))
* **go:** keep the pending Eino module out of the release config; app copy follows the wire rules; lock-free module route; hooks outside the shutdown Once ([d71301b](https://github.com/future-agi/traceAI/commit/d71301bab536ffdaef4f179834eab017e76e8d4a))
* **privacy:** a path without a scheme stays as written ([c4e4435](https://github.com/future-agi/traceAI/commit/c4e4435f14a0d5329d50edc9bd61c9bf8110cb0d))
* **privacy:** a path without a scheme stays as written ([769d925](https://github.com/future-agi/traceAI/commit/769d9257ba2fa6fbf132bb4519c82a27c383126f))
* **privacy:** credential handling inside texts as in go/auto v0.2.1 ([9c9d2f4](https://github.com/future-agi/traceAI/commit/9c9d2f48e486a554b0e6bef2f322d7d1cddad508))
* **privacy:** credential handling inside texts as in go/auto v0.2.1 ([d25ea1f](https://github.com/future-agi/traceAI/commit/d25ea1f779881e1d5996e2f0c5f84ec8f516ad19))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([607ee0c](https://github.com/future-agi/traceAI/commit/607ee0c7658118db01601772a9d233bec59bbcbc))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([5defddd](https://github.com/future-agi/traceAI/commit/5defddd0dd3531d2e76d47c34075c14875ab8c22))
* **privacy:** end a quoted credential value at its closing quote ([#842](https://github.com/future-agi/traceAI/issues/842)) ([6b5a059](https://github.com/future-agi/traceAI/commit/6b5a059c557039c38aaada30ce6e58dda9737f2e))
* **privacy:** hide credential pairs and registered secrets in exports ([cb04244](https://github.com/future-agi/traceAI/commit/cb04244b435d337b53ba0217b29b98566dae2989))
* **privacy:** hide credential pairs and registered secrets in exports ([83f1d4f](https://github.com/future-agi/traceAI/commit/83f1d4f75349fee74c0a3cd2320b104bcde1f6a9))
* **privacy:** keep short names such as __end__ readable in every zero-code agent ([a258b37](https://github.com/future-agi/traceAI/commit/a258b37b7a91923b39d45274b79a01f2c0266045))
* **privacy:** named credentials in result errors and go/eino/auto spans ([551a9a8](https://github.com/future-agi/traceAI/commit/551a9a8e710aa6ff9e29b36271c5fe25be4eaffa))
* **privacy:** named credentials in result errors and go/eino/auto spans ([7d4bb4b](https://github.com/future-agi/traceAI/commit/7d4bb4b04b2fd6206070a4221e0e660facc79310))
* **privacy:** recognise MP3 data from 64 characters on in every zero-code agent ([babd854](https://github.com/future-agi/traceAI/commit/babd85454c6669f20942f77d9b0827b0850bfbc2))
* **privacy:** redact credential pair values when a registered secret ends at or crosses the separator ([#961](https://github.com/future-agi/traceAI/issues/961)) ([c9c18b7](https://github.com/future-agi/traceAI/commit/c9c18b7eb8d634a01038fefcf364c5ca985acc6e))
* **privacy:** registered secrets go out whole in JSON that does not parse ([50c15e3](https://github.com/future-agi/traceAI/commit/50c15e361d8a9289aecb12af392dfa399b2eddf7))
* **release:** give go/auto its own changelog and list a Go changelog only when it exists ([7983d50](https://github.com/future-agi/traceAI/commit/7983d508cba7f15fe2a9534094d4ef3667c31375))
* **release:** give go/auto its own changelog for its GitHub release notes ([f0a6650](https://github.com/future-agi/traceAI/commit/f0a6650c41f0f0c09952d395ea55a9eac170d57f))


### Reverts

* quoted credential value end ([#845](https://github.com/future-agi/traceAI/issues/845)) ([eb8e696](https://github.com/future-agi/traceAI/commit/eb8e696cbe38b4d4260f50faa4397983ce4de8db))
</details>

<details><summary>go/eino: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/go/eino/v0.1.0...go/eino/v0.1.1) (2027-01-01)


### Features

* **go:** Eino blank import  wire-equal masking, per-run dedup, bounded activation and shutdown, release gate ([d0e882c](https://github.com/future-agi/traceAI/commit/d0e882cba848a1dd49158362c1448c475b823899))
* **go:** trace Eino from one blank import ([9cf127a](https://github.com/future-agi/traceAI/commit/9cf127a64ca98415ba00a87c78191eb0defd364f))
* **go:** trace Eino from one blank import through the agent's route ([711e8a9](https://github.com/future-agi/traceAI/commit/711e8a9720ffd2ed627b59561f55b5a7da364ae0))
* **semconv:** add cost, time-to-first-token and coding-agent attributes ([#605](https://github.com/future-agi/traceAI/issues/605)) ([78ae25e](https://github.com/future-agi/traceAI/commit/78ae25ed7f61e278b29b19643b56e63f525a5b27))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **go/auto:** events and links of the Future AGI copy are the ones the SDK kept; a value over the length limit is replaced whole before the cut; the record is bounded ([94c67e6](https://github.com/future-agi/traceAI/commit/94c67e607c0e7de36804542d9964008d36f349f4))
* **go/auto:** events, links and status of a module span are kept raw and replaced with the end-time and export-time snapshots; replace, then cap; one stack trace capture ([fa6ebdd](https://github.com/future-agi/traceAI/commit/fa6ebddd9f15ae7b5f05fec8eece81a03e8f7151))
* **go/auto:** retriever content follows the content switches; known secrets are replaced in the application's copy at the end of the span and in Future AGI's at export; RecordError like the SDK ([b7c4328](https://github.com/future-agi/traceAI/commit/b7c4328080f3186db59611d8905910f5d7c46825))
* **go/eino:** apply credential replacement to recorded error text ([f5758e0](https://github.com/future-agi/traceAI/commit/f5758e064bec253d9ae476690f35676f072d50ea))
* **go/eino:** replace a URL as a whole before credential words ([faf7391](https://github.com/future-agi/traceAI/commit/faf739192b2c3f2430a74cbe6b12407843122434))
* **go:** apply credential replacement to recorded error text ([b396c94](https://github.com/future-agi/traceAI/commit/b396c94b48e625c48f74eb21ef5c8f73bcaba36a))
</details>

<details><summary>go/genai: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/go/genai/v0.1.1...go/genai/v0.1.2) (2027-01-01)


### Features

* **semconv:** add cost, time-to-first-token and coding-agent attributes ([#605](https://github.com/future-agi/traceAI/issues/605)) ([78ae25e](https://github.com/future-agi/traceAI/commit/78ae25ed7f61e278b29b19643b56e63f525a5b27))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>go/openai: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/go/openai/v0.1.0...go/openai/v0.1.1) (2027-01-01)


### Features

* **semconv:** add cost, time-to-first-token and coding-agent attributes ([#605](https://github.com/future-agi/traceAI/issues/605)) ([78ae25e](https://github.com/future-agi/traceAI/commit/78ae25ed7f61e278b29b19643b56e63f525a5b27))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **go:** apply credential replacement to recorded error text ([b396c94](https://github.com/future-agi/traceAI/commit/b396c94b48e625c48f74eb21ef5c8f73bcaba36a))
* **go:** apply credential replacement to recorded OpenAI and Anthropic error text ([ea1358b](https://github.com/future-agi/traceAI/commit/ea1358b5101c284745e0a841c7b548b2d0291799))
* **openai-go:** trace Responses and embeddings with official middleware ([#409](https://github.com/future-agi/traceAI/issues/409)) ([dee2ff8](https://github.com/future-agi/traceAI/commit/dee2ff870a55cd8b670872cda3aed094366ee00f))
</details>

<details><summary>npm-traceai-elevenlabs: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-elevenlabs-v0.1.1...npm-traceai-elevenlabs-v0.1.2) (2027-01-01)


### Features

* **typescript:** send Future AGI keys only to allowed destinations over the SDK's own transport ([e84aa91](https://github.com/future-agi/traceAI/commit/e84aa91d39e049edbe4e0eaae5abbf94b321c27f))
</details>

<details><summary>traceai-transformers: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-transformers-v0.1.0...traceai-transformers-v0.1.1) (2027-01-01)


### Bug Fixes

* allow wrapt 2, prefer active venv Python in fi-instrument, and validate cached decision entries in fi-core ([#889](https://github.com/future-agi/traceAI/issues/889)) ([514311f](https://github.com/future-agi/traceAI/commit/514311fb8788cc26756544799b1d4776a791cf97))
</details>

<details><summary>npm-traceai-agent-core: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-agent-core-v0.1.0...npm-traceai-agent-core-v0.1.1) (2027-01-01)


### Features

* **agent-core:** recognise verified skill loads from coding-agent reads ([ce008dd](https://github.com/future-agi/traceAI/commit/ce008dd040d3662e79f076fdee47ff29e93266a1))
* **agent-core:** recognise verified skill loads from coding-agent reads ([5b9a41f](https://github.com/future-agi/traceAI/commit/5b9a41f5963b5406c6fc9f1a163e94f436a28896))
* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** apply every hiding rule to the whole text ([cbfca0e](https://github.com/future-agi/traceAI/commit/cbfca0e0edc02d19b042ad4b6c012f0e239f8f16))
* **agent-core:** apply every hiding rule to the whole text ([41d34e5](https://github.com/future-agi/traceAI/commit/41d34e567e495fa5682fbe3cac99c56d29f4551e))
* **agent-core:** apply the bounded URI rule only where the unbounded rule matched ([5a30658](https://github.com/future-agi/traceAI/commit/5a30658eb8175233ea7fb224468a6e72576fcb44))
* **agent-core:** apply the value scan's escape rule to a JSON member key ([e256461](https://github.com/future-agi/traceAI/commit/e256461ef5420917f4902a463a20c912b9d6d8b1))
* **agent-core:** apply the value scan's escape rule to a JSON member key ([35ade14](https://github.com/future-agi/traceAI/commit/35ade144cba0a6b6f2f972b5a5d0fc61742c6a6f))
* **agent-core:** clear the reason for dropped spans once later ones arrive ([ee7f19b](https://github.com/future-agi/traceAI/commit/ee7f19be948d486f56bb48dcb24568e9343cf369))
* **agent-core:** compare the two results after the rules of fi-core ([1fa64bd](https://github.com/future-agi/traceAI/commit/1fa64bdb063564bbf6b405e1a69aae1843fdee6e))
* **agent-core:** count the 20,000 characters of a field as characters ([7ec3dfe](https://github.com/future-agi/traceAI/commit/7ec3dfedd1a907d7cfee149cd2d38db52eedc2db))
* **agent-core:** count the 20,000 characters of a field as characters ([24f4f1a](https://github.com/future-agi/traceAI/commit/24f4f1a583bdb78764d8c525479e71b5cda5c437))
* **agent-core:** cover stack outputs in the name/value rule and keep token-count names ([fa1e0ef](https://github.com/future-agi/traceAI/commit/fa1e0ef336ae6d35d378754dab717dea2d90d6be))
* **agent-core:** deliver long turns with full content in every script ([718ebee](https://github.com/future-agi/traceAI/commit/718ebeecbf54c2682a34efb75e373935a0dc3653))
* **agent-core:** fail closed on case-colliding skill paths; count recognizer work in CI ([b0e62c9](https://github.com/future-agi/traceAI/commit/b0e62c9c288d74192f173a7aa3e83b3ce1f85f7e))
* **agent-core:** fail closed on marker tails and find keys after escapes ([4bd164d](https://github.com/future-agi/traceAI/commit/4bd164dca4371dfa00cdab83096e2b24bb140989))
* **agent-core:** hide private keys before the other rules ([675e02f](https://github.com/future-agi/traceAI/commit/675e02f21d37a62accdd35f6924c2974d7fd253a))
* **agent-core:** hide private keys before the other rules ([54b6990](https://github.com/future-agi/traceAI/commit/54b69902d72cfbb1659deccfad9954a571392f20))
* **agent-core:** keep a marker's tail only when no key separator follows ([ba84a68](https://github.com/future-agi/traceAI/commit/ba84a680d4a87756ec2636ada04ed357aca2e24d))
* **agent-core:** keep a pair name a credential name when it also holds a token-usage phrase ([3838090](https://github.com/future-agi/traceAI/commit/3838090e6aee90f8b4f2d34dfd2887c9206946c9))
* **agent-core:** keep separators as key prefixes; redact sensitive flags ([253ee02](https://github.com/future-agi/traceAI/commit/253ee0278822964fae698779b2e8a522120caeca))
* **agent-core:** keep the reason for dropped spans when the rest arrives ([d729cd4](https://github.com/future-agi/traceAI/commit/d729cd43a4d20ab2dd94eaa0a1376066af09d3aa))
* **agent-core:** keep the start of the inputs of many large open tool calls ([ad138ae](https://github.com/future-agi/traceAI/commit/ad138ae6f620279b6b0b026d701bba02600deed2))
* **agent-core:** keep the start of the inputs of many large open tool calls ([9786a9b](https://github.com/future-agi/traceAI/commit/9786a9b88c0468b759501aa1712b0864ccc8be6b))
* **agent-core:** make redaction idempotent and keep escaped quotes valid ([d816cd5](https://github.com/future-agi/traceAI/commit/d816cd5eb1cdbe22b3d7cac5c3e08d9df9ef235b))
* **agent-core:** make redaction idempotent and keep escaped quotes valid ([e1f8965](https://github.com/future-agi/traceAI/commit/e1f89651f474acb0102652b88e8ddb5000505e2e))
* **agent-core:** match token-usage phrases on whole words of a pair name ([6b0e2cc](https://github.com/future-agi/traceAI/commit/6b0e2cc68d44fc1056e9d60e2b85a7df10e2b23f))
* **agent-core:** narrow the redaction change to idempotency and escaped quotes ([03c7a64](https://github.com/future-agi/traceAI/commit/03c7a648ca461a75c837638fc40dd9c53c1dbd74))
* **agent-core:** never leave a bracketed marker as a whole JSON value ([1b1d9c5](https://github.com/future-agi/traceAI/commit/1b1d9c5b6fdd20b7e7b5cb08414f1348510f77b3))
* **agent-core:** read switches like the other SDKs ([329322d](https://github.com/future-agi/traceAI/commit/329322dbb4ffc21de8b7f43f2b183f852cbfc444))
* **agent-core:** read switches like the other SDKs ([c9ed7b7](https://github.com/future-agi/traceAI/commit/c9ed7b7b5ae389a7b214289fd30f5d112dc80b8a))
* **agent-core:** recognise a JSON member from its closing quote, in one pass ([2219c63](https://github.com/future-agi/traceAI/commit/2219c63c5d19bee907d5790c68ca629a45e8d4d6))
* **agent-core:** record a shutdown budget loss when the deadline cuts off a policy check ([0f37726](https://github.com/future-agi/traceAI/commit/0f377269fd4a0b336e1effe0b336d1f4346e9a77))
* **agent-core:** record a shutdown budget loss when the deadline cuts off a policy check ([634e298](https://github.com/future-agi/traceAI/commit/634e2987b3fa8847ea2b7aa2ceb64d87a4abd0de))
* **agent-core:** redact a sensitive value through its own nested value ([ad19c27](https://github.com/future-agi/traceAI/commit/ad19c271db8d58df49acaca6cbc3038435d64259))
* **agent-core:** redact an unquoted credential flag value in free text ([7952077](https://github.com/future-agi/traceAI/commit/7952077cd5733f1f36b3d3c6f4ea22f32376338c))
* **agent-core:** redact an unquoted credential flag value in free text ([84adf0f](https://github.com/future-agi/traceAI/commit/84adf0f1e49b3d4b2339dc7ad321c868af66c538))
* **agent-core:** redact the value of a name/value pair whose name is a credential ([be37262](https://github.com/future-agi/traceAI/commit/be372626ea67388cac5b691634182531f6dc26bc))
* **agent-core:** redact the value of a name/value pair whose name is a credential ([1fc929b](https://github.com/future-agi/traceAI/commit/1fc929b5b66198d2c4cdbf7764caacd9b39996f5))
* **agent-core:** run the credential-flag pass once, on the finished top-level text ([30e8101](https://github.com/future-agi/traceAI/commit/30e8101f4315a31ed1d6340f1c9e48aed4818b1c))
* **agent-core:** send the request body as bytes ([a1cd568](https://github.com/future-agi/traceAI/commit/a1cd568940ef4eb287910448c384e1eead0e0203))
* **agent-core:** show the shared reasons for every adapter ([c400863](https://github.com/future-agi/traceAI/commit/c40086313207d39c18775dcd0b1d18310f44580b))
* **agent-core:** treat a group as private only when no other account uses it ([4d123ac](https://github.com/future-agi/traceAI/commit/4d123acdc80f4d244649113f848f0948bf4467c1))
* **agent-core:** write fi-core's placeholder for credential members in JSON ([f9d2d87](https://github.com/future-agi/traceAI/commit/f9d2d87fbb6dbcd1834394c0ab3e53fd7b8c2cd2))
* **agent-core:** write fi-core's placeholder for credential members in JSON ([26bc1b1](https://github.com/future-agi/traceAI/commit/26bc1b11e160454da7dabd14755b31e8fb0d11a9))
* **agents:** keep oversized content readable and finalize redaction at span end ([#871](https://github.com/future-agi/traceAI/issues/871)) ([f9454fd](https://github.com/future-agi/traceAI/commit/f9454fdbba38907a014e19018d81e588f6ec3189))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** accept project names in any script ([85be085](https://github.com/future-agi/traceAI/commit/85be085a93babb346cff539b0f4a501932bdf0ce))
* **coding-agents:** accept project names in any script ([78e1121](https://github.com/future-agi/traceAI/commit/78e1121392160ba7e48105dff431c00217fa5c01))
* **coding-agents:** add reasons without changing codes and texts ([b37ab8f](https://github.com/future-agi/traceAI/commit/b37ab8f01f0082257017897285ea7ccf8f30ede2))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** keep an older plugin working after a package upgrade ([3b1993b](https://github.com/future-agi/traceAI/commit/3b1993b71741ba4e76f3f3fe2d7b745d0d6c6f9b))
* **coding-agents:** keep content opt-outs when a setting is empty ([b989ea9](https://github.com/future-agi/traceAI/commit/b989ea9fb7e5d44bbb69298dac5d2bc1a12355d2))
* **coding-agents:** keep the approved address after setup ([9f489eb](https://github.com/future-agi/traceAI/commit/9f489eb720653fb19e4b9aa35905503839bba0c8))
* **coding-agents:** keep the approved address after setup ([327e836](https://github.com/future-agi/traceAI/commit/327e836020b84f78f3085fd83bcd65f87e2fc4a2))
* **coding-agents:** match the advice to the reason setup gives ([ce6c147](https://github.com/future-agi/traceAI/commit/ce6c147b5981ceada087b44d97464817f7a54938))
* **coding-agents:** read the group of a login from the files of this machine in Python too ([b518dd8](https://github.com/future-agi/traceAI/commit/b518dd810935ed65c82cbfd76acfc4794b03adab))
* **coding-agents:** say why setup could not find or install an agent ([799ad50](https://github.com/future-agi/traceAI/commit/799ad50644514401d6905c1361501e098e0b7fa5))
* **coding-agents:** say why setup refuses settings or a version ([9ebefed](https://github.com/future-agi/traceAI/commit/9ebefed573514caf73a764b3f003c4c42c4e9997))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([ab5352a](https://github.com/future-agi/traceAI/commit/ab5352a8dddcb5d4e7ed1ce7791a7c03f7312947))
* **deps:** raise OpenTelemetry minimums in eleven TypeScript packages ([a4b215a](https://github.com/future-agi/traceAI/commit/a4b215ae629283bcbe895cba6089aa1014fed311))
* **fi-core:** never learn a redaction marker as a secret ([71fef95](https://github.com/future-agi/traceAI/commit/71fef957843a97ade5996aa572fc73467b670090))
* **fi-core:** never learn a redaction marker as a secret; revert the agent-core placeholder rewrite ([b435458](https://github.com/future-agi/traceAI/commit/b4354582d65aebd7dad55478c0639d8799187f1f))
* **fi-core:** refuse a scheme word plus marker at the registry and in raw query pairs ([eddf95f](https://github.com/future-agi/traceAI/commit/eddf95fa76285d3e0a544eb720365c0bd82c2cf1))
* **goose:** keep the reason of a failed delivery in the status ([c054886](https://github.com/future-agi/traceAI/commit/c0548861a825772cd99d536807f67485908f646d))
* **privacy:** hide credential pairs and registered secrets in exports ([cb04244](https://github.com/future-agi/traceAI/commit/cb04244b435d337b53ba0217b29b98566dae2989))
* **privacy:** hide credential pairs and registered secrets in exports ([83f1d4f](https://github.com/future-agi/traceAI/commit/83f1d4f75349fee74c0a3cd2320b104bcde1f6a9))
* **privacy:** keep public text beside a masked credential ([0bfa6a7](https://github.com/future-agi/traceAI/commit/0bfa6a7cb56a4d7f5ac8f4d69bec289e5097c371))
* use compare range for release notes, pin AgentScope 2.0.12/2.0.13, preserve colliding C# tag values, and honor FI_TRACES_URL ([#885](https://github.com/future-agi/traceAI/issues/885)) ([af9b326](https://github.com/future-agi/traceAI/commit/af9b326636edfdf451603df6669d6279fd687e3c))


### Performance Improvements

* **agent-core:** keep the redaction scans linear on crafted content ([983c630](https://github.com/future-agi/traceAI/commit/983c630b9585e968305641e8a046ed052c58df75))
* **agent-core:** keep the redaction scans linear on crafted content ([daf7247](https://github.com/future-agi/traceAI/commit/daf724794f41dfe168d2b51cdc23c19347443e22))
* **agent-core:** write the attributes of a finished span once ([1fe98fc](https://github.com/future-agi/traceAI/commit/1fe98fc4e7913b6b099b8fb8654819615ac41b69))
* **agent-core:** write the attributes of a finished span once ([49b037c](https://github.com/future-agi/traceAI/commit/49b037cef127be9d177f583fd593b6d774f30812))
</details>

<details><summary>npm-traceai-agents: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-agents-v0.1.0...npm-traceai-agents-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))
* **oh-my-pi-plugin:** support Oh My Pi 19 ([7d1c532](https://github.com/future-agi/traceAI/commit/7d1c532e2836a741b08e82832aacf2ec64d16582))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** read switches like the other SDKs ([329322d](https://github.com/future-agi/traceAI/commit/329322dbb4ffc21de8b7f43f2b183f852cbfc444))
* **agent-core:** read switches like the other SDKs ([c9ed7b7](https://github.com/future-agi/traceAI/commit/c9ed7b7b5ae389a7b214289fd30f5d112dc80b8a))
* **agents:** list Oh My Pi 19 in the registry ([1326d77](https://github.com/future-agi/traceAI/commit/1326d7757e5b390b6392509ddcf966f78623fbe6))
* **agents:** show the next step when a host needs an approval ([8d7e427](https://github.com/future-agi/traceAI/commit/8d7e427a5882d4902ef7db5be0bcc539bb192f71))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **codex-plugin:** recover turn metadata from rollouts ([#618](https://github.com/future-agi/traceAI/issues/618)) ([c3bd791](https://github.com/future-agi/traceAI/commit/c3bd7910e56b6f13e28af6dd482362c7f3488106))
* **coding-agents:** add reasons without changing codes and texts ([b37ab8f](https://github.com/future-agi/traceAI/commit/b37ab8f01f0082257017897285ea7ccf8f30ede2))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** keep an older plugin working after a package upgrade ([3b1993b](https://github.com/future-agi/traceAI/commit/3b1993b71741ba4e76f3f3fe2d7b745d0d6c6f9b))
* **coding-agents:** keep the approved address after setup ([9f489eb](https://github.com/future-agi/traceAI/commit/9f489eb720653fb19e4b9aa35905503839bba0c8))
* **coding-agents:** keep the approved address after setup ([327e836](https://github.com/future-agi/traceAI/commit/327e836020b84f78f3085fd83bcd65f87e2fc4a2))
* **coding-agents:** let a repeated setup keep a working older plugin ([d07d1d7](https://github.com/future-agi/traceAI/commit/d07d1d795eafd5db72758c017b9a5920fded93be))
* **coding-agents:** say why setup could not find or install an agent ([799ad50](https://github.com/future-agi/traceAI/commit/799ad50644514401d6905c1361501e098e0b7fa5))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **openclaw:** accept every OpenClaw release from 2026.10.5 on ([ec28a38](https://github.com/future-agi/traceAI/commit/ec28a381892b784fd03c2223a133971ede9b065c))
* **openclaw:** accept every OpenClaw release from 2026.10.5 on ([c041073](https://github.com/future-agi/traceAI/commit/c0410733df50edf594961bae54bfd715b050176c))
* use compare range for release notes, pin AgentScope 2.0.12/2.0.13, preserve colliding C# tag values, and honor FI_TRACES_URL ([#885](https://github.com/future-agi/traceAI/issues/885)) ([af9b326](https://github.com/future-agi/traceAI/commit/af9b326636edfdf451603df6669d6279fd687e3c))
</details>

<details><summary>npm-traceai-codex-plugin: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-codex-plugin-v0.1.1...npm-traceai-codex-plugin-v0.1.2) (2027-01-01)


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** never leave a bracketed marker as a whole JSON value ([1b1d9c5](https://github.com/future-agi/traceAI/commit/1b1d9c5b6fdd20b7e7b5cb08414f1348510f77b3))
* **agents:** show the next step when a host needs an approval ([8d7e427](https://github.com/future-agi/traceAI/commit/8d7e427a5882d4902ef7db5be0bcc539bb192f71))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** add reasons without changing codes and texts ([b37ab8f](https://github.com/future-agi/traceAI/commit/b37ab8f01f0082257017897285ea7ccf8f30ede2))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** keep an older plugin working after a package upgrade ([3b1993b](https://github.com/future-agi/traceAI/commit/3b1993b71741ba4e76f3f3fe2d7b745d0d6c6f9b))
* **coding-agents:** let a repeated setup keep a working older plugin ([d07d1d7](https://github.com/future-agi/traceAI/commit/d07d1d795eafd5db72758c017b9a5920fded93be))
* **coding-agents:** say why setup refuses settings or a version ([9ebefed](https://github.com/future-agi/traceAI/commit/9ebefed573514caf73a764b3f003c4c42c4e9997))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **fi-core:** never learn a redaction marker as a secret; revert the agent-core placeholder rewrite ([b435458](https://github.com/future-agi/traceAI/commit/b4354582d65aebd7dad55478c0639d8799187f1f))
</details>

<details><summary>npm-traceai-opencode-v1-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-opencode-v1-plugin-v0.1.0...npm-traceai-opencode-v1-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agents:** keep oversized content readable and finalize redaction at span end ([#871](https://github.com/future-agi/traceAI/issues/871)) ([f9454fd](https://github.com/future-agi/traceAI/commit/f9454fdbba38907a014e19018d81e588f6ec3189))
</details>

<details><summary>npm-traceai-antigravity-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-antigravity-plugin-v0.1.0...npm-traceai-antigravity-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-copilot: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-copilot-v0.1.0...npm-traceai-copilot-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** hide private keys before the other rules ([675e02f](https://github.com/future-agi/traceAI/commit/675e02f21d37a62accdd35f6924c2974d7fd253a))
* **agent-core:** hide private keys before the other rules ([54b6990](https://github.com/future-agi/traceAI/commit/54b69902d72cfbb1659deccfad9954a571392f20))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** keep an older plugin working after a package upgrade ([3b1993b](https://github.com/future-agi/traceAI/commit/3b1993b71741ba4e76f3f3fe2d7b745d0d6c6f9b))
* **coding-agents:** say why setup could not find or install an agent ([799ad50](https://github.com/future-agi/traceAI/commit/799ad50644514401d6905c1361501e098e0b7fa5))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **voltagent:** mask tool and request content under hide settings ([75690f9](https://github.com/future-agi/traceAI/commit/75690f9510e9a5ff9c7c6c9ad18c8d96fbe4ed78))
</details>

<details><summary>npm-traceai-hermes-agent: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-hermes-agent-v0.1.0...npm-traceai-hermes-agent-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** show the shared reasons for every adapter ([c400863](https://github.com/future-agi/traceAI/commit/c40086313207d39c18775dcd0b1d18310f44580b))
* **agents:** show the next step when a host needs an approval ([8d7e427](https://github.com/future-agi/traceAI/commit/8d7e427a5882d4902ef7db5be0bcc539bb192f71))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** add reasons without changing codes and texts ([b37ab8f](https://github.com/future-agi/traceAI/commit/b37ab8f01f0082257017897285ea7ccf8f30ede2))
* **coding-agents:** match the advice to the reason setup gives ([ce6c147](https://github.com/future-agi/traceAI/commit/ce6c147b5981ceada087b44d97464817f7a54938))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **hermes-agent:** name a missing Hermes command ([139ba13](https://github.com/future-agi/traceAI/commit/139ba13e67234ebac0d61148bbcb27720c04fe49))
</details>

<details><summary>npm-traceai-openclaw: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-openclaw-v0.1.1...npm-traceai-openclaw-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **openclaw:** accept every OpenClaw release from 2026.10.5 on ([ec28a38](https://github.com/future-agi/traceAI/commit/ec28a381892b784fd03c2223a133971ede9b065c))
* **openclaw:** ask a busy OpenClaw again before setup counts as missing ([81727b9](https://github.com/future-agi/traceAI/commit/81727b92edd57b9b2fe24d471937b45a382a630a))
</details>

<details><summary>npm-traceai-grok-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-grok-plugin-v0.1.0...npm-traceai-grok-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** never leave a bracketed marker as a whole JSON value ([1b1d9c5](https://github.com/future-agi/traceAI/commit/1b1d9c5b6fdd20b7e7b5cb08414f1348510f77b3))
* **agent-core:** show the shared reasons for every adapter ([c400863](https://github.com/future-agi/traceAI/commit/c40086313207d39c18775dcd0b1d18310f44580b))
* **agent-core:** write fi-core's placeholder for credential members in JSON ([f9d2d87](https://github.com/future-agi/traceAI/commit/f9d2d87fbb6dbcd1834394c0ab3e53fd7b8c2cd2))
* **agent-core:** write fi-core's placeholder for credential members in JSON ([26bc1b1](https://github.com/future-agi/traceAI/commit/26bc1b11e160454da7dabd14755b31e8fb0d11a9))
* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* **agents:** show the next step when a host needs an approval ([8d7e427](https://github.com/future-agi/traceAI/commit/8d7e427a5882d4902ef7db5be0bcc539bb192f71))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** add reasons without changing codes and texts ([b37ab8f](https://github.com/future-agi/traceAI/commit/b37ab8f01f0082257017897285ea7ccf8f30ede2))
* **coding-agents:** say why setup refuses settings or a version ([9ebefed](https://github.com/future-agi/traceAI/commit/9ebefed573514caf73a764b3f003c4c42c4e9997))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **coding-agents:** show the version of the installed Claude Code, Goose and Grok hook ([1a616bc](https://github.com/future-agi/traceAI/commit/1a616bc27f7ae565c71d76664ff107f0d48137e6))
* **fi-core:** never learn a redaction marker as a secret; revert the agent-core placeholder rewrite ([b435458](https://github.com/future-agi/traceAI/commit/b4354582d65aebd7dad55478c0639d8799187f1f))
* **grok-plugin:** replace the installed copy when an update is approved ([42f6fab](https://github.com/future-agi/traceAI/commit/42f6faba014f43b9e640cd0ec219750d47a932cd))
* **grok-plugin:** replace the installed copy when an update is approved ([d044853](https://github.com/future-agi/traceAI/commit/d044853b188200fa7fe8520e855112d0d295bdb6))
* **grok-plugin:** show shell output as text ([196edcc](https://github.com/future-agi/traceAI/commit/196edcc279f3b33bb2c0fa2ea163b11ae8beda12))
* **grok-plugin:** show shell output as text ([ef8fd63](https://github.com/future-agi/traceAI/commit/ef8fd6394fb9f04c10ad356b320ed1d5b587caed))
</details>

<details><summary>npm-traceai-muse-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-muse-plugin-v0.1.0...npm-traceai-muse-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** read switches like the other SDKs ([329322d](https://github.com/future-agi/traceAI/commit/329322dbb4ffc21de8b7f43f2b183f852cbfc444))
* **agents:** show the next step when a host needs an approval ([8d7e427](https://github.com/future-agi/traceAI/commit/8d7e427a5882d4902ef7db5be0bcc539bb192f71))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** add reasons without changing codes and texts ([b37ab8f](https://github.com/future-agi/traceAI/commit/b37ab8f01f0082257017897285ea7ccf8f30ede2))
* **coding-agents:** keep content opt-outs when a setting is empty ([b989ea9](https://github.com/future-agi/traceAI/commit/b989ea9fb7e5d44bbb69298dac5d2bc1a12355d2))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
</details>

<details><summary>npm-traceai-gemini-cli: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-gemini-cli-v0.1.0...npm-traceai-gemini-cli-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-kiro-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-kiro-plugin-v0.1.0...npm-traceai-kiro-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))
</details>

<details><summary>npm-traceai-augment-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-augment-plugin-v0.1.0...npm-traceai-augment-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))
</details>

<details><summary>npm-traceai-devin-cascade: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-devin-cascade-v0.1.0...npm-traceai-devin-cascade-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))
</details>

<details><summary>npm-traceai-claude-code: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-claude-code-v0.1.0...npm-traceai-claude-code-v0.1.1) (2027-01-01)


### Features

* **agent-core:** recognise verified skill loads from coding-agent reads ([ce008dd](https://github.com/future-agi/traceAI/commit/ce008dd040d3662e79f076fdee47ff29e93266a1))
* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** never leave a bracketed marker as a whole JSON value ([1b1d9c5](https://github.com/future-agi/traceAI/commit/1b1d9c5b6fdd20b7e7b5cb08414f1348510f77b3))
* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **claude-code:** go on with sessions that an earlier version left waiting ([e898d18](https://github.com/future-agi/traceAI/commit/e898d184af8ac632ac963af88d06e77bcf58b256))
* **claude-code:** keep the session, the question and the start time of a turn ([521e525](https://github.com/future-agi/traceAI/commit/521e52560829750f66b2efcf998ab16c88bf3911))
* **claude-code:** trace forked sessions and the last turn before /exit ([fb9361a](https://github.com/future-agi/traceAI/commit/fb9361a9d0b4e9ad1b5dc62741c9a892be1dcd98))
* **claude-code:** trace forked sessions and the last turn before /exit ([cfec9b6](https://github.com/future-agi/traceAI/commit/cfec9b654b2fd308723d9b71f0c334eff52c3edd))
* **claude-code:** trace prompts that are typed while Claude Code still works ([a576252](https://github.com/future-agi/traceAI/commit/a576252f5d6c36af54218be971275829b56649ba))
* **claude-code:** trace prompts that are typed while Claude Code still works ([b4b6585](https://github.com/future-agi/traceAI/commit/b4b65858a834f0c34c4376a3f0959bec41a0f84e))
* **claude-code:** trace turns with thinking before the last answer ([f518481](https://github.com/future-agi/traceAI/commit/f518481978e5eb094e6fd9a9f71ee81ebaadb46b))
* **claude-code:** trace turns with thinking before the last answer ([dea1110](https://github.com/future-agi/traceAI/commit/dea111088b96ca1d4a0e464bebdad7fba98991ea))
* **coding-agents:** match the advice to the reason setup gives ([ce6c147](https://github.com/future-agi/traceAI/commit/ce6c147b5981ceada087b44d97464817f7a54938))
* **coding-agents:** say why setup could not find or install an agent ([799ad50](https://github.com/future-agi/traceAI/commit/799ad50644514401d6905c1361501e098e0b7fa5))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **coding-agents:** show the version of the installed Claude Code, Goose and Grok hook ([1a616bc](https://github.com/future-agi/traceAI/commit/1a616bc27f7ae565c71d76664ff107f0d48137e6))
* **fi-core:** never learn a redaction marker as a secret; revert the agent-core placeholder rewrite ([b435458](https://github.com/future-agi/traceAI/commit/b4354582d65aebd7dad55478c0639d8799187f1f))
</details>

<details><summary>npm-traceai-cursor-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-cursor-plugin-v0.1.0...npm-traceai-cursor-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))
* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agent-core:** never leave a bracketed marker as a whole JSON value ([1b1d9c5](https://github.com/future-agi/traceAI/commit/1b1d9c5b6fdd20b7e7b5cb08414f1348510f77b3))
* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **fi-core:** never learn a redaction marker as a secret; revert the agent-core placeholder rewrite ([b435458](https://github.com/future-agi/traceAI/commit/b4354582d65aebd7dad55478c0639d8799187f1f))
</details>

<details><summary>npm-traceai-goose: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-goose-v0.1.0...npm-traceai-goose-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** count the 20,000 characters of a field as characters ([7ec3dfe](https://github.com/future-agi/traceAI/commit/7ec3dfedd1a907d7cfee149cd2d38db52eedc2db))
* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** say why setup could not find or install an agent ([799ad50](https://github.com/future-agi/traceAI/commit/799ad50644514401d6905c1361501e098e0b7fa5))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **coding-agents:** show the version of the installed Claude Code, Goose and Grok hook ([1a616bc](https://github.com/future-agi/traceAI/commit/1a616bc27f7ae565c71d76664ff107f0d48137e6))
* **goose:** keep the reason of a failed delivery in the status ([c054886](https://github.com/future-agi/traceAI/commit/c0548861a825772cd99d536807f67485908f646d))
* **goose:** keep the time for content when an answer is saved late ([841c131](https://github.com/future-agi/traceAI/commit/841c13180ce42082ceb102043535aaa42eb15abf))
* **goose:** send every step of a very long turn before the hook ends ([021fcd2](https://github.com/future-agi/traceAI/commit/021fcd2a79e5d006eddf50a6572765e0f032d2c7))
</details>

<details><summary>npm-traceai-oh-my-pi-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-oh-my-pi-plugin-v0.1.0...npm-traceai-oh-my-pi-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))
* **oh-my-pi-plugin:** support Oh My Pi 19 ([7d1c532](https://github.com/future-agi/traceAI/commit/7d1c532e2836a741b08e82832aacf2ec64d16582))
* **oh-my-pi-plugin:** support Oh My Pi 19 ([3fcb4e0](https://github.com/future-agi/traceAI/commit/3fcb4e0de7c882b3f54182e6a2689b2130fc37d0))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** keep an older plugin working after a package upgrade ([3b1993b](https://github.com/future-agi/traceAI/commit/3b1993b71741ba4e76f3f3fe2d7b745d0d6c6f9b))
* **coding-agents:** let a repeated setup keep a working older plugin ([d07d1d7](https://github.com/future-agi/traceAI/commit/d07d1d795eafd5db72758c017b9a5920fded93be))
* **oh-my-pi-plugin:** give generations the text of tool results ([0568194](https://github.com/future-agi/traceAI/commit/0568194bf468a800b8836ba338967cbd071b05b1))
* **oh-my-pi-plugin:** give generations the text of tool results ([59e6251](https://github.com/future-agi/traceAI/commit/59e6251b2dd6cfc2203fbadb677dbd146cc74b8f))
</details>

<details><summary>npm-traceai-opencode-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-opencode-plugin-v0.1.0...npm-traceai-opencode-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>npm-traceai-pi-plugin: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-pi-plugin-v0.1.0...npm-traceai-pi-plugin-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agent-core:** accept folders of a user-private group ([cea45c0](https://github.com/future-agi/traceAI/commit/cea45c07f14254c4805c9b57cf84f2715c140964))
* **agent-core:** accept folders of a user-private group ([89380fd](https://github.com/future-agi/traceAI/commit/89380fd5965efedf8bc8644422566c9941287fd1))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **coding-agents:** keep an older plugin working after a package upgrade ([8374fb2](https://github.com/future-agi/traceAI/commit/8374fb299f744e8a456cc7de43346cb5ce796591))
* **coding-agents:** keep an older plugin working after a package upgrade ([3b1993b](https://github.com/future-agi/traceAI/commit/3b1993b71741ba4e76f3f3fe2d7b745d0d6c6f9b))
* **coding-agents:** let a repeated setup keep a working older plugin ([d07d1d7](https://github.com/future-agi/traceAI/commit/d07d1d795eafd5db72758c017b9a5920fded93be))
* **coding-agents:** say why setup could not find or install an agent ([799ad50](https://github.com/future-agi/traceAI/commit/799ad50644514401d6905c1361501e098e0b7fa5))
* **coding-agents:** show the next step of setup ([4736b72](https://github.com/future-agi/traceAI/commit/4736b7207e1f0f27fd1a00369345ab614aabd178))
* **pi-plugin:** uninstall and update the plugin that an older release installed ([698964c](https://github.com/future-agi/traceAI/commit/698964ce2e112c1a0d433b1cb9fff553206ce06d))
* **pi-plugin:** uninstall and update the plugin that an older release installed ([3cc77b7](https://github.com/future-agi/traceAI/commit/3cc77b7a5c42869aa3a754b807d1759c733cb63c))
</details>

<details><summary>npm-traceai-vscode-extension: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/npm-traceai-vscode-extension-v0.1.0...npm-traceai-vscode-extension-v0.1.1) (2027-01-01)


### Features

* **agents:** one-command coding-agent tracing (fi-agent CLI, 14 adapters, VS Code extension) ([#609](https://github.com/future-agi/traceAI/issues/609)) ([9104fa9](https://github.com/future-agi/traceAI/commit/9104fa9f830ad28be3f217b926393249a2832d67))


### Bug Fixes

* **agents:** build workspace dependencies on a plain pnpm install ([#616](https://github.com/future-agi/traceAI/issues/616)) ([4791b1a](https://github.com/future-agi/traceAI/commit/4791b1a7f990a2fbe86c6e1ff01de38dadc80c41))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>traceai-elasticsearch: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-elasticsearch-v0.1.0...traceai-elasticsearch-v0.1.1) (2027-01-01)


### Bug Fixes

* **instrumentors:** apply hide settings to provider-specific attributes ([eb01bb0](https://github.com/future-agi/traceAI/commit/eb01bb029137ec4a12de39d695b5a8592d2cefa2))
* **instrumentors:** apply hide settings to provider-specific attributes ([a54447f](https://github.com/future-agi/traceAI/commit/a54447f19347f45024ed7d094f3f6597d774baef))
</details>

<details><summary>traceai-marqo: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-marqo-v0.1.0...traceai-marqo-v0.1.1) (2027-01-01)


### Bug Fixes

* **instrumentors:** apply hide settings to provider-specific attributes ([eb01bb0](https://github.com/future-agi/traceAI/commit/eb01bb029137ec4a12de39d695b5a8592d2cefa2))
* **instrumentors:** apply hide settings to provider-specific attributes ([a54447f](https://github.com/future-agi/traceAI/commit/a54447f19347f45024ed7d094f3f6597d774baef))
* **marqo:** bound add_documents capture and guard span start ([49b688c](https://github.com/future-agi/traceAI/commit/49b688c141a22a46a86e7f37636219f9ee276d4f))
* **sagemaker,marqo:** keep the caller's exception context when tracing steps aside ([d7382d3](https://github.com/future-agi/traceAI/commit/d7382d327acccc26dcbbe80ff03d47ed7e8883ee))
* **sagemaker,marqo:** surface body read errors, keep zero tokens, bound document capture ([6277e22](https://github.com/future-agi/traceAI/commit/6277e222e09c633b9dc7fd26bfccf283446281c5))
</details>

<details><summary>traceai-watsonx: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-watsonx-v0.1.0...traceai-watsonx-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **openrouter,watsonx:** record the tool calls of a chat response ([553dd7d](https://github.com/future-agi/traceAI/commit/553dd7d86eb371fba8af54b226072b4bb337fbeb))
* **openrouter,watsonx:** record the tool calls of a chat response ([5b71afb](https://github.com/future-agi/traceAI/commit/5b71afb70f8fa7357ca3755cd80b9c5791835ff8))
* **openrouter:** give the output message of a tool call its role and text ([7fa9934](https://github.com/future-agi/traceAI/commit/7fa9934632a1c35331e1a52a553345b5d38c01cb))
</details>

<details><summary>traceai-openrouter: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-openrouter-v0.1.0...traceai-openrouter-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **openrouter,watsonx:** record the tool calls of a chat response ([553dd7d](https://github.com/future-agi/traceAI/commit/553dd7d86eb371fba8af54b226072b4bb337fbeb))
* **openrouter,watsonx:** record the tool calls of a chat response ([5b71afb](https://github.com/future-agi/traceAI/commit/5b71afb70f8fa7357ca3755cd80b9c5791835ff8))
* **openrouter:** an answer that tracing cannot read reaches the application ([fa14650](https://github.com/future-agi/traceAI/commit/fa14650c5e9e6e12334279ab8f6821101220d682))
* **openrouter:** give the output message of a tool call its role and text ([7fa9934](https://github.com/future-agi/traceAI/commit/7fa9934632a1c35331e1a52a553345b5d38c01cb))
</details>

<details><summary>traceai-sagemaker: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-sagemaker-v0.1.0...traceai-sagemaker-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* raise fi-instrumentation-otel minimum floor to &gt;=1.1.0 across remaining Python packages ([#890](https://github.com/future-agi/traceAI/issues/890)) ([68a2b74](https://github.com/future-agi/traceAI/commit/68a2b74cab79e195d5991928a6835ab672d34507))
* **sagemaker,marqo:** keep the caller's exception context when tracing steps aside ([d7382d3](https://github.com/future-agi/traceAI/commit/d7382d327acccc26dcbbe80ff03d47ed7e8883ee))
* **sagemaker,marqo:** surface body read errors, keep zero tokens, bound document capture ([6277e22](https://github.com/future-agi/traceAI/commit/6277e222e09c633b9dc7fd26bfccf283446281c5))
* **sagemaker:** surface any response body read error; keep zero output tokens ([0e10bdc](https://github.com/future-agi/traceAI/commit/0e10bdc5619ad01fb886dfe6f21f23932c1b4444))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-writer: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-writer-v0.1.0...traceai-writer-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **python:** end the span of a stream that the program drops ([d69cc06](https://github.com/future-agi/traceAI/commit/d69cc06d06ad8c523d7815ad48fc62706ba04469))
* **python:** end the span of a stream that the program drops ([e037b90](https://github.com/future-agi/traceAI/commit/e037b90efe53c2d0464bbe25f6e14b247ce042ee))
* **writer:** keep SDK types for isinstance and keep what a failed stream received ([#789](https://github.com/future-agi/traceAI/issues/789)) ([1d86959](https://github.com/future-agi/traceAI/commit/1d8695970ded3b0bbe1fa13a79abff57047dfca3))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-alephalpha: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-alephalpha-v0.1.0...traceai-alephalpha-v0.1.1) (2027-01-01)


### Bug Fixes

* **alephalpha:** output.value takes choice 0's text only and every multi-choice response records per-index content ([7db6bbe](https://github.com/future-agi/traceAI/commit/7db6bbea45f7d2c3a12e64c6cd4f98b147b1cc2a))
* **alephalpha:** record every completion and keep a failed stream's partial output ([#788](https://github.com/future-agi/traceAI/issues/788)) ([1e64e89](https://github.com/future-agi/traceAI/commit/1e64e894f64989d74252b9a6466bb50137c284c4))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* **alephalpha:** list stream and several-choice entries under Unreleased ([#793](https://github.com/future-agi/traceAI/issues/793)) ([ef406b8](https://github.com/future-agi/traceAI/commit/ef406b854fdb04aa8cf730d6a90ca471c7278465))
* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-agentspec: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-agentspec-v0.1.0...traceai-agentspec-v0.1.1) (2027-01-01)


### Features

* **agentspec:** trace Oracle Agent Spec agents, flows, LLM generations and tools; register zero-code auto-instrumentation ([0ae3eb5](https://github.com/future-agi/traceAI/commit/0ae3eb5da56c9c67a1dd4702be68a35d4b953ae1))
* **agentspec:** trace Oracle Agent Spec, zero-code ([53c9d0c](https://github.com/future-agi/traceAI/commit/53c9d0c71d58fdb59b16ced770c0d9ca5c8cc223))


### Bug Fixes

* **agentspec:** do not retain closed traces' processors; nest under the nearest translated ancestor; bound pyagentspec below 27 ([052c868](https://github.com/future-agi/traceAI/commit/052c8682924fc726a1f383d3e8d22ac801570fd2))
* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>traceai-promptflow: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/traceai-promptflow-v0.1.0...traceai-promptflow-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **promptflow:** a stream read to the end is not marked incomplete when Prompt flow's finalization raises ([80ae3b4](https://github.com/future-agi/traceAI/commit/80ae3b4792f6aafd6f469d1c7b20dee36d9996ea))
* **promptflow:** trace promptflow-core installs zero-code and keep a failed stream's output ([#790](https://github.com/future-agi/traceAI/issues/790)) ([fc9f101](https://github.com/future-agi/traceAI/commit/fc9f10111291b9e7dd2c4b3b90f3e5e8ef6efc39))


### Documentation

* name the observe project type in quick starts ([2ccf905](https://github.com/future-agi/traceAI/commit/2ccf905a926ef546893b716a145e14d05d835244))
* name the observe project type in quick starts ([4c8300a](https://github.com/future-agi/traceAI/commit/4c8300abb83f6c655bd65a3c303cd2932445f191))
</details>

<details><summary>go/langchaingo: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/go/langchaingo/v0.1.0...go/langchaingo/v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **langchaingo:** follow FI_HIDE_INPUT_MESSAGES and read the whole conversation ([fff4982](https://github.com/future-agi/traceAI/commit/fff498258b54e2698fded4d6292aecb1c0fa2293))
* **langchaingo:** let the example honor FI_BASE_URL ([e705713](https://github.com/future-agi/traceAI/commit/e70571389c8af48a9abf5794dfc84cb81f925f99))
* **langchaingo:** let the example honor FI_BASE_URL ([2071def](https://github.com/future-agi/traceAI/commit/2071def1054f693addb350ce374f0e3fe0b117d6))
* **langchaingo:** record every input message with its role ([38d1cf6](https://github.com/future-agi/traceAI/commit/38d1cf6c1f66a539bcbf432d747c5def395dff7e))
* **langchaingo:** record every input message with its role ([bdf0662](https://github.com/future-agi/traceAI/commit/bdf0662cbdfd6dc5b950e721add3bfe9bf55035e))
</details>

<details><summary>ruby-traceai-auto: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/ruby-traceai-auto-v0.1.0...ruby-traceai-auto-v0.1.1) (2027-01-01)


### Features

* fi.sampling.ratio on spans kept by head sampling across the traceAI SDKs ([83045af](https://github.com/future-agi/traceAI/commit/83045af7e40ee19dd953e803c921f755649e9690))
* honour OTEL_TRACES_SAMPLER and add sampler options across the traceAI SDKs ([bfbee83](https://github.com/future-agi/traceAI/commit/bfbee83a0a9f5c9ad6a4b4afba6592a3fd9d0c2d))
* **privacy:** hide overlapping registered values and escaped spellings in every runtime ([0e7d0cd](https://github.com/future-agi/traceAI/commit/0e7d0cd597e845143aa575dbd0f48897568240b8))
* **privacy:** record source positions through URL rewrites across all six runtimes ([#956](https://github.com/future-agi/traceAI/issues/956)) ([a1277f3](https://github.com/future-agi/traceAI/commit/a1277f328271467a4c6366b126f63e0498f7051a))
* **ruby/auto:** select the head sampler from OTEL_TRACES_SAMPLER when FI_SAMPLE_RATE is not set ([8bac05b](https://github.com/future-agi/traceAI/commit/8bac05be2232bacb82830ecbc0c897471e5ecfd8))
* **ruby:** add the traceai-auto zero-code gem ([68375d4](https://github.com/future-agi/traceAI/commit/68375d4c1b771aa22ffefd91412911d391168a68))
* **ruby:** adopt privacy catalog version 3 in traceai-auto ([c9fb5cf](https://github.com/future-agi/traceAI/commit/c9fb5cfe50f8917b99f88e74e96940696d231925))
* **ruby:** export through an HTTPS proxy with CONNECT and full TLS verification ([0649a91](https://github.com/future-agi/traceAI/commit/0649a91a983f3273637be33587f20e29174beed6))
* **ruby:** key transport: one trailing dot, case-insensitive loopback, one warning under threads, opt-in fixed at construction, one refusal warning ([d85fda1](https://github.com/future-agi/traceAI/commit/d85fda1db494c2df038ef8b794bd9d3040a11dab))
* **ruby:** one gate for FI key transport: TLS for FI hosts, plaintext opt-in, loopback peer check, redirects refused ([92afb78](https://github.com/future-agi/traceAI/commit/92afb7803a64864b68fda51bfb062b92dc99cf75))
* **ruby:** one gate for FI key transport: TLS for FI hosts, plaintext opt-in, loopback peer check, redirects refused ([f215769](https://github.com/future-agi/traceAI/commit/f21576987d0829378b7270f5ed75e11bb7c2ede9))
* **ruby:** propagate sampled trace probability ([ce07773](https://github.com/future-agi/traceAI/commit/ce0777396d4bb016bdc16645f41356be705d6168))
* **ruby:** RubyLLM chat and tool spans from the instrumentation events, zero-code ([66ab70b](https://github.com/future-agi/traceAI/commit/66ab70b0fe98670bf7a2e9fecc43dbfe66284da0))
* **ruby:** RubyLLM chat and tool spans, zero-code ([bab165a](https://github.com/future-agi/traceAI/commit/bab165a596340b1261cca158a4e231c416f0b058))
* **ruby:** send Future AGI keys only over a checked transport ([844abc7](https://github.com/future-agi/traceAI/commit/844abc7b044af3e7946e8527569034cef3ecbeeb))
* **ruby:** start tracing after Bundler.require and adopt a provider set later ([73352b4](https://github.com/future-agi/traceAI/commit/73352b43781e5a150298d5f649e8b1e0dfc82013))
* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **genkit:** enforce error and content privacy on native spans ([#898](https://github.com/future-agi/traceAI/issues/898)) ([54bec59](https://github.com/future-agi/traceAI/commit/54bec590c9248bb19a9b2530dcf47bb105fdaffb))
* **java, ruby:** put fi at the left of the W3C tracestate when adding or updating it ([f2602b5](https://github.com/future-agi/traceAI/commit/f2602b5e7e864a0455ec0de6ecc9cc89e16be0b6))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([607ee0c](https://github.com/future-agi/traceAI/commit/607ee0c7658118db01601772a9d233bec59bbcbc))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([5defddd](https://github.com/future-agi/traceAI/commit/5defddd0dd3531d2e76d47c34075c14875ab8c22))
* **privacy:** end a quoted credential value at its closing quote ([#842](https://github.com/future-agi/traceAI/issues/842)) ([6b5a059](https://github.com/future-agi/traceAI/commit/6b5a059c557039c38aaada30ce6e58dda9737f2e))
* **privacy:** hide credential pairs and registered secrets in exports ([cb04244](https://github.com/future-agi/traceAI/commit/cb04244b435d337b53ba0217b29b98566dae2989))
* **privacy:** hide credential pairs and registered secrets in exports ([83f1d4f](https://github.com/future-agi/traceAI/commit/83f1d4f75349fee74c0a3cd2320b104bcde1f6a9))
* **privacy:** keep short names such as __end__ readable in every zero-code agent ([a258b37](https://github.com/future-agi/traceAI/commit/a258b37b7a91923b39d45274b79a01f2c0266045))
* **privacy:** recognise MP3 data from 64 characters on in every zero-code agent ([babd854](https://github.com/future-agi/traceAI/commit/babd85454c6669f20942f77d9b0827b0850bfbc2))
* **privacy:** redact credential pair values when a registered secret ends at or crosses the separator ([#961](https://github.com/future-agi/traceAI/issues/961)) ([c9c18b7](https://github.com/future-agi/traceAI/commit/c9c18b7eb8d634a01038fefcf364c5ca985acc6e))
* **ruby:** always put fi at the left of the tracestate ([a35a045](https://github.com/future-agi/traceAI/commit/a35a045deabe7ab50f157eb952ca120886ab7c3f))
* **ruby:** an AI request during an explicit init waits for the new setup ([773edb0](https://github.com/future-agi/traceAI/commit/773edb0fc8274a9353d7e51698fe70473a1eae1d))
* **ruby:** an explicit init cannot drop the AI request that is starting ([335bdc8](https://github.com/future-agi/traceAI/commit/335bdc80f09c3ea0a0b75db0b5be83f2775a2467))
* **ruby:** an unrunnable media probe fails the suite instead of skipping; CI expects proven hooks on a supported SDK; the warning says content, events and links are not exported ([aeb46b4](https://github.com/future-agi/traceAI/commit/aeb46b424ea80f5f5220ff45b8ff724952852993))
* **ruby:** bound one span's scrub work, fail closed, keep hide settings and identity past the bound ([df0210d](https://github.com/future-agi/traceAI/commit/df0210d61a549c5cfcfab1eaa510c43db8e6bda5))
* **ruby:** bound raw body credential discovery and enforce registry caps ([#891](https://github.com/future-agi/traceAI/issues/891)) ([7a62e2d](https://github.com/future-agi/traceAI/commit/7a62e2d1686dcb2293bbb3c72501c1b88cd142f2))
* **ruby:** bound the overlapping-secrets matcher's work per value ([64b8c80](https://github.com/future-agi/traceAI/commit/64b8c80b6c3b978e3ecabc45fb18810f855843a8))
* **ruby:** clear inherited state at invalid-parent root boundaries ([9afb909](https://github.com/future-agi/traceAI/commit/9afb90994ba98705319af6c1407fa462b5b0ba18))
* **ruby:** close the startup window from every finished AI request ([f1d2848](https://github.com/future-agi/traceAI/commit/f1d28480c2ecda07c9762918155cc4bf60bc4aa3))
* **ruby:** declare the OpenTelemetry SDK floor the span snapshot needs (1.10) and an exporter floor that resolves with it ([982795c](https://github.com/future-agi/traceAI/commit/982795cadd33a16806932244640a3d8bf977745f))
* **ruby:** do not learn the session id as a secret from a request body ([8907c78](https://github.com/future-agi/traceAI/commit/8907c7848639cd491b38fa0d3babea1d09b95f79))
* **ruby:** end every wait of the traceai-auto startup hooks with a startup window ([b563c67](https://github.com/future-agi/traceAI/commit/b563c676e67ffda9f0a1c51bb1c862700b3c753f))
* **ruby:** evict the right-most tracestate member to add fi ([e33ca00](https://github.com/future-agi/traceAI/commit/e33ca007fc4392c9f21fd002a9278492f0185d3a))
* **ruby:** export the session id set through traceai-auto as set ([850f38b](https://github.com/future-agi/traceAI/commit/850f38bc2094e76a9d25b2dbe70b02e79fadb448))
* **ruby:** export with OpenTelemetry SDK 1.3 to 1.9 and verify span hooks at startup ([fdebc1d](https://github.com/future-agi/traceAI/commit/fdebc1d7daa2dc6ed41413561194797684a13092))
* **ruby:** forward spans from OpenTelemetry SDKs whose span data has no parent_span_is_remote ([e6126e0](https://github.com/future-agi/traceAI/commit/e6126e0d70dfb232a14de3f953e5bcf197676c83))
* **ruby:** hide content when a hide switch has a value the agent does not know ([af7f385](https://github.com/future-agi/traceAI/commit/af7f38532af26485eb4e4c6e100d70ef11a22d07))
* **ruby:** ignore a config-file base_url unless its key pair comes from the same file ([3d91949](https://github.com/future-agi/traceAI/commit/3d91949fe1337a7fa49a883133b55b740209f832))
* **ruby:** inherit parent sampling ratios at every local root rate ([b1ab18d](https://github.com/future-agi/traceAI/commit/b1ab18d7d6f49ebd0ae729ffa38a3bbf76948a6f))
* **ruby:** install traceai-auto's Rack instrumentation after the application's setup ([2947732](https://github.com/future-agi/traceAI/commit/29477325cf1f235cc0a89019024d6cab561b229b))
* **ruby:** keep the session id out of the secrets in HTTPX's serialized headers too ([f1ecd5d](https://github.com/future-agi/traceAI/commit/f1ecd5d2d7f901ba3bacf336c9465eec1c275267))
* **ruby:** keep the session id out of the secrets when a header or query repeats it ([ae1e909](https://github.com/future-agi/traceAI/commit/ae1e9092b701f93087cab18603cee3dc0c596479))
* **ruby:** keep traceai-auto media bookkeeping from raising into span calls ([5384eff](https://github.com/future-agi/traceAI/commit/5384efffdbd7bf2a6abcee1384a7453b78b915e4))
* **ruby:** let net_http and httpx in FI_INSTRUMENTATIONS enable that transport ([2351f5e](https://github.com/future-agi/traceAI/commit/2351f5e7f72af0f3555d2ef2cd922b89c13733ab))
* **ruby:** let the traceai-auto executable load the agent that ships with it ([f1bcd66](https://github.com/future-agi/traceAI/commit/f1bcd6631fd77cba2786d770be4f937fc2e8e7a0))
* **ruby:** load OpenSSL for traceai-auto's https export when it is safe ([a029402](https://github.com/future-agi/traceAI/commit/a0294021b60dc5c46768102e71814c41a883f531))
* **ruby:** make the traceai-auto doctor test the collector where it is run ([d04cc87](https://github.com/future-agi/traceAI/commit/d04cc875955b1f884ba79e247d84b684dd09d55f))
* **ruby:** never let traceai-auto take over the application's OpenTelemetry provider ([5c6e1d4](https://github.com/future-agi/traceAI/commit/5c6e1d438f255e4fcb645011d74025f4dc2efdf3))
* **ruby:** omit media when the SDK span hooks cannot be verified; copy events and links of any shape ([33cd218](https://github.com/future-agi/traceAI/commit/33cd2181d5aad17b8ec3ca155b7ab327372f4d2c))
* **ruby:** overlapping known secrets are replaced as a whole on every copy ([de3a37a](https://github.com/future-agi/traceAI/commit/de3a37a4214b0a31e626d27a003e521f3d60fa53))
* **ruby:** preserve classification and media evidence during ratio admission ([f9d19eb](https://github.com/future-agi/traceAI/commit/f9d19ebc3d69bc0aff24c0c2590cdc0f82355f80))
* **ruby:** preserve eligible sampling ratios across span limits ([8780d45](https://github.com/future-agi/traceAI/commit/8780d457a907fd9c71b153019f163adbd5a54723))
* **ruby:** print each traceai-auto configuration warning once ([c25b373](https://github.com/future-agi/traceAI/commit/c25b37306741c7a7ce6c026bff381d2ea531dc4d))
* **ruby:** read a hide setting in futureagi.toml however its value is written ([4717e2f](https://github.com/future-agi/traceAI/commit/4717e2f3ddf03b3a7e32b77bc438588da2da7282))
* **ruby:** read every hide line in futureagi.toml however it is written ([27066ba](https://github.com/future-agi/traceAI/commit/27066ba16eeede937e3b7a2fcdf99ac28f883262))
* **ruby:** read secrets and resource values as UTF-8 under any locale ([f3db744](https://github.com/future-agi/traceAI/commit/f3db744a92cdb6c803c8e7684fcdef049f2fa7ca))
* **ruby:** read the session id of the first AI request before the agent has started ([2a54ff7](https://github.com/future-agi/traceAI/commit/2a54ff70c6ab0e83265a282d6bbbaa62d87bef20))
* **ruby:** read traceai-auto configuration as UTF-8 under any locale ([ba87d0c](https://github.com/future-agi/traceAI/commit/ba87d0ccc385711bad1ecdd4afae9a4632352fb8))
* **ruby:** report a hide switch by its state, never by its text ([ea1e8fa](https://github.com/future-agi/traceAI/commit/ea1e8faa50f3071d63649942ee9e1ceda7c39905))
* **ruby:** run traceai-auto media bookkeeping only on spans it can export ([fe4cd05](https://github.com/future-agi/traceAI/commit/fe4cd0542b64727b4ba25acd11b2e02d591bfbe4))
* **ruby:** secrets that overlap are replaced as a whole through derived variants ([df67fdb](https://github.com/future-agi/traceAI/commit/df67fdb86d5bbb09ec63b98dcca444c251d713bf))
* **ruby:** send only AI spans from traceai-auto to Future AGI ([e4b17a9](https://github.com/future-agi/traceAI/commit/e4b17a9f8dad587f5937df6ae804c26e03e2b1d5))
* **ruby:** span bound follow-ups  media context from original attributes, one normalisation per span, capped secret runs ([0650417](https://github.com/future-agi/traceAI/commit/0650417cf7b96dfa80b7b69fd617080dbed98bac))
* **ruby:** start traceai-auto only on an AI request or an explicit init ([598dd5d](https://github.com/future-agi/traceAI/commit/598dd5dc6f5f29017d5a1f49500f2ea281d043f8))
* **ruby:** stop traceai-auto from hooking every method call ([658da0c](https://github.com/future-agi/traceAI/commit/658da0cee7db371ffc34dc208ad612d308a66b03))
* **ruby:** stop traceai-auto from replacing the SIGTERM handler ([385e897](https://github.com/future-agi/traceAI/commit/385e8975a52198ba3719d9d39e8ea9e568c2b308))
* **ruby:** use the application's loaded OpenTelemetry SDK even without every default gem selected ([f80f999](https://github.com/future-agi/traceAI/commit/f80f999800373dcaebfd2bd3d5642d6a757e1f9f))
* **ruby:** warn once when a config file is there but cannot be used ([d340ed0](https://github.com/future-agi/traceAI/commit/d340ed04c5d9409a8e440e5b4a04c333f6a91aa9))
* **ruby:** warn when traceai-auto is still waiting for Bundler.setup at exit ([61101e1](https://github.com/future-agi/traceAI/commit/61101e10cf70d1b8e7ae27b97aeeb4dfcdb940b1))


### Reverts

* quoted credential value end ([#845](https://github.com/future-agi/traceAI/issues/845)) ([eb8e696](https://github.com/future-agi/traceAI/commit/eb8e696cbe38b4d4260f50faa4397983ce4de8db))
</details>

<details><summary>npm-traceai-n8n: 0.1.2</summary>

## [0.1.2](https://github.com/future-agi/traceAI/compare/npm-traceai-n8n-v0.1.1...npm-traceai-n8n-v0.1.2) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
</details>

<details><summary>ruby-traceai-openai: 0.1.1</summary>

## [0.1.1](https://github.com/future-agi/traceAI/compare/ruby-traceai-openai-v0.1.0...ruby-traceai-openai-v0.1.1) (2027-01-01)


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **ruby-openai:** support openai 1.x ([78a0d43](https://github.com/future-agi/traceAI/commit/78a0d43ee9ee84aad5f2e2edada3f7683bfeb3e3))
* **ruby-openai:** support openai 1.x ([d8c943e](https://github.com/future-agi/traceAI/commit/d8c943e6207f0d57b5c05d411ee7620d14eedf46))
</details>

<details><summary>nuget-fi-instrumentation-otel: 1.1.0</summary>

## [1.1.0](https://github.com/future-agi/traceAI/compare/nuget-fi-instrumentation-otel-v1.0.1...nuget-fi-instrumentation-otel-v1.1.0) (2027-01-01)


### Features

* **csharp:** a sampler option on TraceAI.Register, and the auto agent honours OTEL_TRACES_SAMPLER when FI_SAMPLE_RATE is not set ([12c5371](https://github.com/future-agi/traceAI/commit/12c5371e06da3465610ee988965db03a3f7a2f95))
* **csharp:** one decision for every key-carrying request: TLS to Future AGI, plaintext opt-in, no proxy for plaintext, no redirects, ambient headers ([b1946b3](https://github.com/future-agi/traceAI/commit/b1946b3b4f89b54af6a7c176db2f1b02a789adea))
* **csharp:** propagate known head-sampling ratios on owned providers ([10e0973](https://github.com/future-agi/traceAI/commit/10e0973845699763773ea13f028e9eaf204d51ad))
* **csharp:** send Future AGI keys only to allowed destinations ([a42d045](https://github.com/future-agi/traceAI/commit/a42d0456321975e3f490058d0313feed595d451b))
* fi.sampling.ratio on spans kept by head sampling across the traceAI SDKs ([83045af](https://github.com/future-agi/traceAI/commit/83045af7e40ee19dd953e803c921f755649e9690))
* honour OTEL_TRACES_SAMPLER and add sampler options across the traceAI SDKs ([bfbee83](https://github.com/future-agi/traceAI/commit/bfbee83a0a9f5c9ad6a4b4afba6592a3fd9d0c2d))
* record gen_ai.tool.call.id on Python and C# tool spans ([#818](https://github.com/future-agi/traceAI/issues/818)) ([b023930](https://github.com/future-agi/traceAI/commit/b023930e43b09477e4232f05cb7c44a06a04d92a))
* **semconv:** add cost, time-to-first-token and coding-agent attributes ([#605](https://github.com/future-agi/traceAI/issues/605)) ([78ae25e](https://github.com/future-agi/traceAI/commit/78ae25ed7f61e278b29b19643b56e63f525a5b27))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **csharp:** inherit sampled parent ratios at any local root rate ([2283d46](https://github.com/future-agi/traceAI/commit/2283d460a238be7353625db06a13b67dc2a9c8ac))
* **csharp:** no proxy for any plaintext key send, keep the exporter timeout, narrow the known-secret scope ([9673151](https://github.com/future-agi/traceAI/commit/967315165a26bdfc2046d33f3ffea260b8d96032))
* **csharp:** screen ambient exporter headers on the unescaped text and at Register, refuse hosts whose Host and IdnHost differ, keep registered secrets in the shared state in recency order, exact messages and CHANGELOG ([61e8a7c](https://github.com/future-agi/traceAI/commit/61e8a7cb965061d78b4134e2a98e82aa4f40b39a))
* **fi-instrumentation-otel:** enforce tracing privacy controls ([#366](https://github.com/future-agi/traceAI/issues/366)) ([d48fe33](https://github.com/future-agi/traceAI/commit/d48fe3317b10daa8dc66b0344a8018811a7a68e8))
* **java,csharp:** mask parity with the Python SDK under hide settings ([3e4f3ba](https://github.com/future-agi/traceAI/commit/3e4f3ba00360f9645b0e133ee8490ab0bd1c3509))
* **java,csharp:** message flags hide the value keys; route tool-call arguments and embedding text through the masker ([5744bd0](https://github.com/future-agi/traceAI/commit/5744bd0824e91a45976ba379f05823ac6f6645a4))
* **java:** mask every content key Python masks through FITracer.setAttribute and TraceConfig.maskAttribute ([0b838c4](https://github.com/future-agi/traceAI/commit/0b838c40adc37068f022a34440d56cd7cc2e334e))
</details>

<details><summary>nuget-TraceAI.AutoInstrumentation: 1.1.0</summary>

## [1.1.0](https://github.com/future-agi/traceAI/compare/nuget-TraceAI.AutoInstrumentation-v1.0.1...nuget-TraceAI.AutoInstrumentation-v1.1.0) (2027-01-01)


### Features

* **csharp-auto:** trace ASP.NET Core chat clients, embeddings and agents with no code changes ([6f3ccbd](https://github.com/future-agi/traceAI/commit/6f3ccbd3ec964e5c5325ee6d4bc637864588a1bf))
* **csharp-auto:** trace Microsoft.Extensions.AI and Agents in ASP.NET Core hosts with no application code ([fd276a7](https://github.com/future-agi/traceAI/commit/fd276a7ac977e11289b393d6d6c9adaaeb87daa0))
* **csharp:** .NET zero-code startup hook (TraceAI.AutoInstrumentation) ([d17a25a](https://github.com/future-agi/traceAI/commit/d17a25a051fd4f2ffdc9ad3533c996fbc376c624))
* **csharp:** a sampler option on TraceAI.Register, and the auto agent honours OTEL_TRACES_SAMPLER when FI_SAMPLE_RATE is not set ([12c5371](https://github.com/future-agi/traceAI/commit/12c5371e06da3465610ee988965db03a3f7a2f95))
* **csharp:** explicit provider-response root for logprob tokens in the startup hook ([bb5001d](https://github.com/future-agi/traceAI/commit/bb5001d7e6c5691be90da26ea5fe51741a79ba51))
* **csharp:** one decision for every key-carrying request: TLS to Future AGI, plaintext opt-in, no proxy for plaintext, no redirects, ambient headers ([b1946b3](https://github.com/future-agi/traceAI/commit/b1946b3b4f89b54af6a7c176db2f1b02a789adea))
* **csharp:** pack the startup hook as a NuGet package ([af89e2d](https://github.com/future-agi/traceAI/commit/af89e2d20050b0bc5598a4a92e7ef938fa8afbf1))
* **csharp:** propagate known head-sampling ratios on owned providers ([10e0973](https://github.com/future-agi/traceAI/commit/10e0973845699763773ea13f028e9eaf204d51ad))
* **csharp:** protect timing attributes in startup hook attribute projection ([ce1bd5d](https://github.com/future-agi/traceAI/commit/ce1bd5dd13d831fbf5efe56fe24ea9e100edbdf1))
* **csharp:** record prompt and response content by default in ASP.NET Core hosts ([99a2714](https://github.com/future-agi/traceAI/commit/99a27142a4f61cf83783808a00236411c70eaa73))
* **csharp:** record prompt and response content by default in ASP.NET Core hosts ([0d82a1e](https://github.com/future-agi/traceAI/commit/0d82a1eb0315b766d1dc8b9f80aa06ee705dedbd))
* **csharp:** redact credential-shaped values in startup hook exports ([3414866](https://github.com/future-agi/traceAI/commit/3414866fb8480c42666d29a8c6e83e56f370d8e8))
* **csharp:** replace known secrets on both span copies ([0f87245](https://github.com/future-agi/traceAI/commit/0f872453996f31c6307b3c70a7120c8dc77d5336))
* **csharp:** send Future AGI keys only to allowed destinations ([a42d045](https://github.com/future-agi/traceAI/commit/a42d0456321975e3f490058d0313feed595d451b))
* fi.sampling.ratio on spans kept by head sampling across the traceAI SDKs ([83045af](https://github.com/future-agi/traceAI/commit/83045af7e40ee19dd953e803c921f755649e9690))
* honour OTEL_TRACES_SAMPLER and add sampler options across the traceAI SDKs ([bfbee83](https://github.com/future-agi/traceAI/commit/bfbee83a0a9f5c9ad6a4b4afba6592a3fd9d0c2d))
* **privacy:** hide overlapping registered values and escaped spellings in every runtime ([0e7d0cd](https://github.com/future-agi/traceAI/commit/0e7d0cd597e845143aa575dbd0f48897568240b8))
* **privacy:** record source positions through URL rewrites across all six runtimes ([#956](https://github.com/future-agi/traceAI/issues/956)) ([a1277f3](https://github.com/future-agi/traceAI/commit/a1277f328271467a4c6366b126f63e0498f7051a))
* zero-code auto-instrumentation for Node.js, Python, Go, Java, Ruby, .NET ([00a6c29](https://github.com/future-agi/traceAI/commit/00a6c29a2822cb94d655ee1558da57626e41baa1))


### Bug Fixes

* bring 193 reviewed pull requests into dev ([5d5df3d](https://github.com/future-agi/traceAI/commit/5d5df3d14732f218b25e7969a05c8645d8086126))
* **csharp-auto:** factory registrations use the same ownership path as type registrations; free an unused wrapper; no generated types without dynamic code ([f5c76ce](https://github.com/future-agi/traceAI/commit/f5c76cee715e464c8619c7f68354f2c279a3a5de))
* **csharp-auto:** hosting startup skips open generics, leaves owned instances alone, keeps content off by default; wire its tests into the solution and CI ([66310aa](https://github.com/future-agi/traceAI/commit/66310aa287d0cc96371730cad81e4cfe81ea326f))
* **csharp-auto:** type registrations are built with ActivatorUtilities, no keyed or extra descriptors; the content variable counts as true only when it says true ([f1943b1](https://github.com/future-agi/traceAI/commit/f1943b10183accb496627d1cd918613e4875a1bc))
* **csharp-auto:** type registrations hand the container an owner that releases the wrapper and the implementation once, async when possible ([09e8154](https://github.com/future-agi/traceAI/commit/09e815444a1f26629a4b502376c7307f34c92c0a))
* **csharp-auto:** type registrations resolve a private keyed implementation with the original lifetime; the standard content variable is not overridden to true ([4576bc6](https://github.com/future-agi/traceAI/commit/4576bc6ff7ca4778023ca0b01b4eec36e42731be))
* **csharp:** a blank FI_* env value never overrides the file; keep TOML literal content switch; warn on unrecognised value; note content only for kept registrations; exact hide wording ([8936fd7](https://github.com/future-agi/traceAI/commit/8936fd708959e1a0cf30f50252dbbb0bcb163b5b))
* **csharp:** a blank FI_BASE_URL stops the agent, a blank FI_CONFIG_FILE reads no file and a blank FI_WIRE_CAPTURE is off; per-key table and exact docs ([6e1d540](https://github.com/future-agi/traceAI/commit/6e1d5405d9fd656388142da6090f6ebb535a92ba))
* **csharp:** check the startup hook's private runtime members once and warn by name ([02b16a0](https://github.com/future-agi/traceAI/commit/02b16a09a59c21bc0bdf83a2f6cf17ee008324a2))
* **csharp:** export the FI context session id as set from the startup hook ([e49f804](https://github.com/future-agi/traceAI/commit/e49f804da52e3caf81e49f2d91afa1d946ba54d8))
* **csharp:** expose owned ratio propagation context ([e5987d5](https://github.com/future-agi/traceAI/commit/e5987d5b2f1db80b5e791688246b7118944fb2cd))
* **csharp:** FI keys and credential values stay pinned without a bound, the Future AGI copy's operation name is replaced from the unreplaced name, exact README and CHANGELOG ([f2eb482](https://github.com/future-agi/traceAI/commit/f2eb482a8c032e5258714608b29627cefaf15555))
* **csharp:** hide content when a hide switch has a value the startup hook does not know ([df362f6](https://github.com/future-agi/traceAI/commit/df362f6d98e29fab48534a52f19fb9bef12293db))
* **csharp:** hide error details in startup hook exports when content is hidden ([f9380e9](https://github.com/future-agi/traceAI/commit/f9380e91c67819773a5dd4a0aec086a30eb075e8))
* **csharp:** ignore hide-flag values the startup hook does not recognise ([751aa80](https://github.com/future-agi/traceAI/commit/751aa80fbdf43fbb55fc2cc4e2297fd820bb6978))
* **csharp:** inherit sampled parent ratios at any local root rate ([2283d46](https://github.com/future-agi/traceAI/commit/2283d460a238be7353625db06a13b67dc2a9c8ac))
* **csharp:** keep the most recent RegisterSecret values when the registry is full ([700781d](https://github.com/future-agi/traceAI/commit/700781dbd1999ca61339b341ec95ad8b134d40e8))
* **csharp:** keep the startup hook out of the application's sampling decisions ([c9ce25c](https://github.com/future-agi/traceAI/commit/c9ce25c8eabb21c2ad6557b6cc90cd51c8f703a1))
* **csharp:** keep the startup hook's OpenTelemetry out of the SDK version matrix ([40ad7a9](https://github.com/future-agi/traceAI/commit/40ad7a9817e1fb0e7e0156621d3fb71e74bb22cc))
* **csharp:** keep wire-span values unreplaced for the Future AGI copy, replace overlapping known secrets as one span, take one snapshot per copy ([e060b09](https://github.com/future-agi/traceAI/commit/e060b09714b2f5cc94d0d2f9437fd2250317bdf4))
* **csharp:** never write the startup hook's tags to application activities ([db53d58](https://github.com/future-agi/traceAI/commit/db53d58e0b4165a1ead6354f18c2ed93b9037a97))
* **csharp:** no proxy for any plaintext key send, keep the exporter timeout, narrow the known-secret scope ([9673151](https://github.com/future-agi/traceAI/commit/967315165a26bdfc2046d33f3ffea260b8d96032))
* **csharp:** observe outgoing HTTP calls without creating activities in the startup hook ([902c128](https://github.com/future-agi/traceAI/commit/902c1281a12bd392af8391f14d948fe90a3c017a))
* **csharp:** publish one startup hook payload for .NET 8 and .NET 10 applications ([6c1b8d3](https://github.com/future-agi/traceAI/commit/6c1b8d3673d528bff0f42766ce4c0c65c06e603d))
* **csharp:** read a hide setting in futureagi.toml however its value is written ([eab5cd8](https://github.com/future-agi/traceAI/commit/eab5cd81a4ebc3a5f726dd5c6956d8fe1f399fe0))
* **csharp:** rename a local that hid the link context in the export snapshot ([74b5dcc](https://github.com/future-agi/traceAI/commit/74b5dccacef25ccc47e0769422ad15688ff5bbf6))
* **csharp:** replace every secret the agent knows in request-context values on the spans the application's own providers see ([820c693](https://github.com/future-agi/traceAI/commit/820c693471a3a8a5fb5de5db7298291b8914ae56))
* **csharp:** replace known secrets before value shapes and caps, pin FI keys outside the LRU, keep unreplaced wire values off the Activity ([b81a3bb](https://github.com/future-agi/traceAI/commit/b81a3bb43f794e618efd65b36dc0aa741980ddac))
* **csharp:** resolve host suppression and context accessors once in the startup hook ([c3b2875](https://github.com/future-agi/traceAI/commit/c3b287591d275aa10c6b8755e50df8712e9fc592))
* **csharp:** screen ambient exporter headers on the unescaped text and at Register, refuse hosts whose Host and IdnHost differ, keep registered secrets in the shared state in recency order, exact messages and CHANGELOG ([61e8a7c](https://github.com/future-agi/traceAI/commit/61e8a7cb965061d78b4134e2a98e82aa4f40b39a))
* **csharp:** send web request spans only for requests that made an AI call ([0bd8694](https://github.com/future-agi/traceAI/commit/0bd8694f5d433dc0147114116aa46a1e8c775b7e))
* **csharp:** serialize borrowed exporter provider updates with ConditionalWeakTable lock ([#892](https://github.com/future-agi/traceAI/issues/892)) ([ca06aa0](https://github.com/future-agi/traceAI/commit/ca06aa008e13fe852dd1b3e5f6fd89ac2735af66))
* **csharp:** smaller startup hook footprint on application requests and startup ([f830f13](https://github.com/future-agi/traceAI/commit/f830f133f9e52288f1529781750de8391e49ab60))
* **csharp:** sweep a borrowed non-OTLP exporter's resource at each export ([ed8e6b9](https://github.com/future-agi/traceAI/commit/ed8e6b967008080d4ed152859897c543d3549d05))
* **genkit:** enforce error and content privacy on native spans ([#898](https://github.com/future-agi/traceAI/issues/898)) ([54bec59](https://github.com/future-agi/traceAI/commit/54bec590c9248bb19a9b2530dcf47bb105fdaffb))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([607ee0c](https://github.com/future-agi/traceAI/commit/607ee0c7658118db01601772a9d233bec59bbcbc))
* **privacy:** credential value shapes scan in linear time in every SDK, tokens replaced whole ([5defddd](https://github.com/future-agi/traceAI/commit/5defddd0dd3531d2e76d47c34075c14875ab8c22))
* **privacy:** end a quoted credential value at its closing quote ([#842](https://github.com/future-agi/traceAI/issues/842)) ([6b5a059](https://github.com/future-agi/traceAI/commit/6b5a059c557039c38aaada30ce6e58dda9737f2e))
* **privacy:** hide credential pairs and registered secrets in exports ([cb04244](https://github.com/future-agi/traceAI/commit/cb04244b435d337b53ba0217b29b98566dae2989))
* **privacy:** hide credential pairs and registered secrets in exports ([83f1d4f](https://github.com/future-agi/traceAI/commit/83f1d4f75349fee74c0a3cd2320b104bcde1f6a9))
* **privacy:** keep short names such as __end__ readable in every zero-code agent ([a258b37](https://github.com/future-agi/traceAI/commit/a258b37b7a91923b39d45274b79a01f2c0266045))
* **privacy:** recognise MP3 data from 64 characters on in every zero-code agent ([babd854](https://github.com/future-agi/traceAI/commit/babd85454c6669f20942f77d9b0827b0850bfbc2))
* **privacy:** redact credential pair values when a registered secret ends at or crosses the separator ([#961](https://github.com/future-agi/traceAI/issues/961)) ([c9c18b7](https://github.com/future-agi/traceAI/commit/c9c18b7eb8d634a01038fefcf364c5ca985acc6e))
* **privacy:** sweep the resource a borrowed exporter reads, and check sweep work is linear ([ce989c1](https://github.com/future-agi/traceAI/commit/ce989c1e59a37ea864e10ae4ab242b44df76b571))
* use compare range for release notes, pin AgentScope 2.0.12/2.0.13, preserve colliding C# tag values, and honor FI_TRACES_URL ([#885](https://github.com/future-agi/traceAI/issues/885)) ([af9b326](https://github.com/future-agi/traceAI/commit/af9b326636edfdf451603df6669d6279fd687e3c))


### Reverts

* quoted credential value end ([#845](https://github.com/future-agi/traceAI/issues/845)) ([eb8e696](https://github.com/future-agi/traceAI/commit/eb8e696cbe38b4d4260f50faa4397983ce4de8db))
</details>

---
This PR was generated with [Release Please](https://github.com/googleapis/release-please). See [documentation](https://github.com/googleapis/release-please#release-please).