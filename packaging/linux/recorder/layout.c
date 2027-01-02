// Writes layout.blood: the numbers and struct offsets of NVIDIA's encoder and of PipeWire, taken from their own headers.
// Only needed after a change here. nvEncodeAPI.h comes from github.com/FFmpeg/nv-codec-headers, tag n12.1.14.0:
//   cc -I <folder with nvEncodeAPI.h> layout.c -o /tmp/layout $(pkg-config --cflags libpipewire-0.3) && /tmp/layout > layout.blood
#include <stddef.h>
#include <stdio.h>
#include <nvEncodeAPI.h>
#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#include <spa/param/buffers.h>
#include <spa/param/video/format-utils.h>

#define V(name, x) printf("pub const %s: u64 = %llu\n", name, (unsigned long long)(x));
#define V32(name, x) V(name, (unsigned)(x))
#define SIZE(name, t) V(name "_SIZE", sizeof(t))
#define AT(name, t, f) V(name, offsetof(t, f))
#define GUID_(name, g) { union { GUID guid; unsigned long long half[2]; } u = {.guid = g}; \
    V(name "_LO", u.half[0]) V(name "_HI", u.half[1]) }
#define BIT(name, expr) { NV_ENC_CONFIG c = {0}; c.expr = 1; unsigned *w = (unsigned *)&c; \
    for (size_t i = 0; i < sizeof c / 4; i++) if (w[i]) { V(name "_AT", i * 4) V(name "_BIT", w[i]) } }

int main(void) {
    puts("// Written by layout.c, do not edit.\nnamespace recorder.nv\n");
    V32("API_VERSION", NVENCAPI_VERSION)
    V32("FUNCTIONS_VER", NV_ENCODE_API_FUNCTION_LIST_VER) SIZE("FUNCTIONS", NV_ENCODE_API_FUNCTION_LIST)
#define F(n, f) AT("FN_" n, NV_ENCODE_API_FUNCTION_LIST, f)
    F("OPEN", nvEncOpenEncodeSessionEx) F("PRESET", nvEncGetEncodePresetConfigEx) F("INIT", nvEncInitializeEncoder)
    F("CREATE_OUTPUT", nvEncCreateBitstreamBuffer) F("DESTROY_OUTPUT", nvEncDestroyBitstreamBuffer) F("ENCODE", nvEncEncodePicture)
    F("LOCK", nvEncLockBitstream) F("UNLOCK", nvEncUnlockBitstream) F("REGISTER", nvEncRegisterResource)
    F("UNREGISTER", nvEncUnregisterResource) F("MAP", nvEncMapInputResource) F("UNMAP", nvEncUnmapInputResource)
    F("DESTROY", nvEncDestroyEncoder) F("SEQUENCE", nvEncGetSequenceParams)
#define S(n, t) V32(n "_VER", NV_ENC_##t##_VER) SIZE(n, NV_ENC_##t)
    S("SESSION", OPEN_ENCODE_SESSION_EX_PARAMS)
    AT("SESSION_TYPE", NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS, deviceType) AT("SESSION_API", NV_ENC_OPEN_ENCODE_SESSION_EX_PARAMS, apiVersion)
    V("DEVICE_OPENGL", NV_ENC_DEVICE_TYPE_OPENGL)
    S("INIT", INITIALIZE_PARAMS)
#define I(n, f) AT("INIT_" n, NV_ENC_INITIALIZE_PARAMS, f)
    I("CODEC", encodeGUID) I("PRESET", presetGUID) I("WIDTH", encodeWidth) I("HEIGHT", encodeHeight) I("DAR_WIDTH", darWidth)
    I("DAR_HEIGHT", darHeight) I("FPS_NUM", frameRateNum) I("FPS_DEN", frameRateDen) I("DECIDE_TYPES", enablePTD)
    I("CONFIG", encodeConfig) I("TUNING", tuningInfo)
    V32("CONFIG_VER", NV_ENC_CONFIG_VER) SIZE("CONFIG", NV_ENC_CONFIG)
#define C(n, f) AT("CONFIG_" n, NV_ENC_CONFIG, f)
    C("PROFILE", profileGUID) C("GOP", gopLength) C("INTERVAL", frameIntervalP) C("RC_MODE", rcParams.rateControlMode)
    C("AVERAGE", rcParams.averageBitRate) C("MAX", rcParams.maxBitRate) C("VBV", rcParams.vbvBufferSize)
    C("VBV_START", rcParams.vbvInitialDelay) C("QUALITY", rcParams.targetQuality)
    C("H264_IDR", encodeCodecConfig.h264Config.idrPeriod) C("HEVC_IDR", encodeCodecConfig.hevcConfig.idrPeriod)
    C("H264_VUI", encodeCodecConfig.h264Config.h264VUIParameters) C("HEVC_VUI", encodeCodecConfig.hevcConfig.hevcVUIParameters)
    BIT("AQ", rcParams.enableAQ) BIT("H264_REPEAT", encodeCodecConfig.h264Config.repeatSPSPPS)
    BIT("HEVC_REPEAT", encodeCodecConfig.hevcConfig.repeatSPSPPS)
#define U(n, f) AT("VUI_" n, NV_ENC_CONFIG_H264_VUI_PARAMETERS, f)
    U("SIGNAL", videoSignalTypePresentFlag) U("FORMAT", videoFormat) U("FULL_RANGE", videoFullRangeFlag)
    U("COLOUR", colourDescriptionPresentFlag) U("PRIMARIES", colourPrimaries) U("TRANSFER", transferCharacteristics) U("MATRIX", colourMatrix)
    V32("PRESET_VER", NV_ENC_PRESET_CONFIG_VER) SIZE("PRESET", NV_ENC_PRESET_CONFIG) AT("PRESET_CONFIG", NV_ENC_PRESET_CONFIG, presetCfg)
    S("REGISTER", REGISTER_RESOURCE)
#define R(n, f) AT("REGISTER_" n, NV_ENC_REGISTER_RESOURCE, f)
    R("TYPE", resourceType) R("WIDTH", width) R("HEIGHT", height) R("PITCH", pitch) R("RESOURCE", resourceToRegister)
    R("RESULT", registeredResource) R("FORMAT", bufferFormat)
    V("RESOURCE_GL", NV_ENC_INPUT_RESOURCE_TYPE_OPENGL_TEX) V("FORMAT_NV12", NV_ENC_BUFFER_FORMAT_NV12)
    S("MAP", MAP_INPUT_RESOURCE) AT("MAP_RESOURCE", NV_ENC_MAP_INPUT_RESOURCE, registeredResource)
    AT("MAP_RESULT", NV_ENC_MAP_INPUT_RESOURCE, mappedResource) AT("MAP_FORMAT", NV_ENC_MAP_INPUT_RESOURCE, mappedBufferFmt)
    S("OUTPUT", CREATE_BITSTREAM_BUFFER) AT("OUTPUT_RESULT", NV_ENC_CREATE_BITSTREAM_BUFFER, bitstreamBuffer)
    S("PICTURE", PIC_PARAMS)
#define Q(n, f) AT("PICTURE_" n, NV_ENC_PIC_PARAMS, f)
    Q("WIDTH", inputWidth) Q("HEIGHT", inputHeight) Q("PITCH", inputPitch) Q("FLAGS", encodePicFlags) Q("INPUT", inputBuffer)
    Q("TIME", inputTimeStamp) Q("OUTPUT", outputBitstream) Q("FORMAT", bufferFmt) Q("STRUCT", pictureStruct)
    V("STRUCT_FRAME", NV_ENC_PIC_STRUCT_FRAME) V("FLAG_IDR", NV_ENC_PIC_FLAG_FORCEIDR) V("FLAG_END", NV_ENC_PIC_FLAG_EOS)
    S("LOCK", LOCK_BITSTREAM)
#define L(n, f) AT("LOCK_" n, NV_ENC_LOCK_BITSTREAM, f)
    L("OUTPUT", outputBitstream) L("LENGTH", bitstreamSizeInBytes) L("DATA", bitstreamBufferPtr) L("KIND", pictureType)
    L("TIME", outputTimeStamp) V("KIND_IDR", NV_ENC_PIC_TYPE_IDR)
    S("SEQUENCE", SEQUENCE_PARAM_PAYLOAD)
#define D(n, f) AT("SEQUENCE_" n, NV_ENC_SEQUENCE_PARAM_PAYLOAD, f)
    D("CAPACITY", inBufferSize) D("DATA", spsppsBuffer) D("LENGTH", outSPSPPSPayloadSize)
    V("RC_VBR", NV_ENC_PARAMS_RC_VBR) V("RC_CBR", NV_ENC_PARAMS_RC_CBR)
    V("TUNING_QUALITY", NV_ENC_TUNING_INFO_HIGH_QUALITY) V("TUNING_LATENCY", NV_ENC_TUNING_INFO_LOW_LATENCY)
    GUID_("H264", NV_ENC_CODEC_H264_GUID) GUID_("HEVC", NV_ENC_CODEC_HEVC_GUID)
    GUID_("HIGH", NV_ENC_H264_PROFILE_HIGH_GUID) GUID_("MAIN", NV_ENC_HEVC_PROFILE_MAIN_GUID)
    GUID_("P1", NV_ENC_PRESET_P1_GUID) GUID_("P3", NV_ENC_PRESET_P3_GUID) GUID_("P5", NV_ENC_PRESET_P5_GUID)

    puts("\nnamespace recorder.spa\n");
    V("ID", SPA_TYPE_Id) V("INT", SPA_TYPE_Int) V("LONG", SPA_TYPE_Long) V("RECTANGLE", SPA_TYPE_Rectangle) V("FRACTION", SPA_TYPE_Fraction)
    V("ARRAY", SPA_TYPE_Array) V("OBJECT", SPA_TYPE_Object) V("CHOICE", SPA_TYPE_Choice)
    V("CHOICE_NONE", SPA_CHOICE_None) V("CHOICE_RANGE", SPA_CHOICE_Range) V("CHOICE_ENUM", SPA_CHOICE_Enum) V("CHOICE_FLAGS", SPA_CHOICE_Flags)
    V("FORMAT_OBJECT", SPA_TYPE_OBJECT_Format) V("BUFFERS_OBJECT", SPA_TYPE_OBJECT_ParamBuffers) V("META_OBJECT", SPA_TYPE_OBJECT_ParamMeta)
    V("PARAM_ENUM_FORMAT", SPA_PARAM_EnumFormat) V("PARAM_FORMAT", SPA_PARAM_Format) V("PARAM_BUFFERS", SPA_PARAM_Buffers) V("PARAM_META", SPA_PARAM_Meta)
    V("MEDIA_TYPE", SPA_FORMAT_mediaType) V("MEDIA_SUBTYPE", SPA_FORMAT_mediaSubtype)
    V("VIDEO", SPA_MEDIA_TYPE_video) V("AUDIO", SPA_MEDIA_TYPE_audio) V("RAW", SPA_MEDIA_SUBTYPE_raw)
    V("VIDEO_FORMAT", SPA_FORMAT_VIDEO_format) V("VIDEO_MODIFIER", SPA_FORMAT_VIDEO_modifier) V("VIDEO_SIZE", SPA_FORMAT_VIDEO_size)
    V("VIDEO_RATE", SPA_FORMAT_VIDEO_framerate) V("VIDEO_MAX_RATE", SPA_FORMAT_VIDEO_maxFramerate)
    V("BGRX", SPA_VIDEO_FORMAT_BGRx) V("BGRA", SPA_VIDEO_FORMAT_BGRA) V("RGBX", SPA_VIDEO_FORMAT_RGBx) V("RGBA", SPA_VIDEO_FORMAT_RGBA)
    V("AUDIO_FORMAT", SPA_FORMAT_AUDIO_format) V("AUDIO_RATE", SPA_FORMAT_AUDIO_rate) V("AUDIO_CHANNELS", SPA_FORMAT_AUDIO_channels)
    V("AUDIO_POSITION", SPA_FORMAT_AUDIO_position) V("S16_LE", SPA_AUDIO_FORMAT_S16_LE) V("LEFT", SPA_AUDIO_CHANNEL_FL) V("RIGHT", SPA_AUDIO_CHANNEL_FR)
    V("MANDATORY", SPA_POD_PROP_FLAG_MANDATORY) V("DONT_FIXATE", SPA_POD_PROP_FLAG_DONT_FIXATE)
    V("BUFFERS_TYPE", SPA_PARAM_BUFFERS_dataType) V("DATA_POINTER", SPA_DATA_MemPtr) V("DATA_MEMFD", SPA_DATA_MemFd) V("DATA_DMABUF", SPA_DATA_DmaBuf)
    V("META_TYPE", SPA_PARAM_META_type) V("META_BYTES", SPA_PARAM_META_size) V("META_HEADER", SPA_META_Header) V("HEADER_SIZE", sizeof(struct spa_meta_header))
    V("FLAG_CONNECT", PW_STREAM_FLAG_AUTOCONNECT) V("FLAG_MAP", PW_STREAM_FLAG_MAP_BUFFERS) V("FLAG_STAY", PW_STREAM_FLAG_DONT_RECONNECT)
    V("INPUT", PW_DIRECTION_INPUT) V("ANY", PW_ID_ANY)
    V("EVENTS_VERSION", PW_VERSION_STREAM_EVENTS) SIZE("EVENTS", struct pw_stream_events)
    AT("ON_STATE", struct pw_stream_events, state_changed) AT("ON_PARAM", struct pw_stream_events, param_changed) AT("ON_PROCESS", struct pw_stream_events, process)
    AT("ON_REMOVE", struct pw_stream_events, remove_buffer)
    AT("PW_BUFFER", struct pw_buffer, buffer) AT("BUFFER_METAS", struct spa_buffer, n_metas) AT("BUFFER_DATAS", struct spa_buffer, n_datas)
    AT("BUFFER_META", struct spa_buffer, metas) AT("BUFFER_DATA", struct spa_buffer, datas)
    SIZE("DATA", struct spa_data) SIZE("META", struct spa_meta) AT("DATA_TYPE", struct spa_data, type) AT("DATA_FD", struct spa_data, fd)
    AT("DATA_ADDRESS", struct spa_data, data) AT("DATA_CHUNK", struct spa_data, chunk) AT("DATA_MAX", struct spa_data, maxsize)
    AT("CHUNK_OFFSET", struct spa_chunk, offset) AT("CHUNK_LENGTH", struct spa_chunk, size) AT("CHUNK_STRIDE", struct spa_chunk, stride)
    AT("CHUNK_FLAGS", struct spa_chunk, flags) V("CHUNK_CORRUPTED", SPA_CHUNK_FLAG_CORRUPTED)
    AT("META_KIND", struct spa_meta, type) AT("META_DATA", struct spa_meta, data) AT("HEADER_TIME", struct spa_meta_header, pts)
    return 0;
}
