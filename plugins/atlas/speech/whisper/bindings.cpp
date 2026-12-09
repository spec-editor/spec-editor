// Original Atlas single-thread browser bridge; Apache-2.0. Whisper.cpp is MIT.
#include <whisper.h>
#include <emscripten/bind.h>
#include <cstdint>
#include <string>
#include <vector>

uintptr_t create_context(const std::string &path) {
    auto parameters=whisper_context_default_params();
    parameters.use_gpu=false;
    return reinterpret_cast<uintptr_t>(whisper_init_from_file_with_params(path.c_str(),parameters));
}
std::string transcribe_audio(uintptr_t handle,emscripten::val audio,const std::string &language) {
    auto *context=reinterpret_cast<whisper_context *>(handle);
    if(!context)return "";
    auto samples=emscripten::convertJSArrayToNumberVector<float>(audio);
    auto parameters=whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
    parameters.n_threads=1;
    parameters.language=language.c_str();
    parameters.translate=false;
    parameters.no_context=true;
    parameters.print_realtime=false;
    parameters.print_progress=false;
    parameters.print_timestamps=false;
    parameters.print_special=false;
    if(whisper_full(context,parameters,samples.data(),static_cast<int>(samples.size()))!=0)return "";
    std::string result;
    for(int segment=0;segment<whisper_full_n_segments(context);++segment)result+=whisper_full_get_segment_text(context,segment);
    return result;
}
void release_context(uintptr_t handle){if(handle)whisper_free(reinterpret_cast<whisper_context *>(handle));}
EMSCRIPTEN_BINDINGS(atlas_whisper) {
    emscripten::function("createContext",&create_context);
    emscripten::function("transcribeAudio",&transcribe_audio);
    emscripten::function("releaseContext",&release_context);
}
