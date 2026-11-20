#define _CRT_SECURE_NO_WARNINGS
#include <algorithm>
#include <array>
#include <atomic>
#include <cerrno>
#include <cstdarg>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
#ifndef _WIN32
#include <unistd.h>
#ifdef __linux__
#include <fcntl.h>
#include <sys/syscall.h>
#endif
#endif
static void need(bool ok,const char* why){if(!ok){std::fprintf(stderr,"FAIL: %s\n",why);std::exit(1);}}
std::mutex mu;
std::map<std::string,std::vector<uint8_t>> files;
struct Stream{std::string path; size_t offset=0;};
std::map<FILE*,std::unique_ptr<Stream>> live;
std::vector<std::string> messages;
std::string mode;
unsigned writes=0,closes=0,fail_write=0;
const std::vector<uint8_t> previous={'p','r','e','v','i','o','u','s'};
void logf(const char* format,...){char text[2048];va_list args;va_start(args,format);std::vsnprintf(text,sizeof text,format,args);va_end(args);std::lock_guard lk(mu);messages.emplace_back(text);}
FILE* png_open(const char* name,const char* access){
    std::lock_guard lk(mu);
    if(mode=="open-failure"){errno=EACCES;return nullptr;}
    if(std::strchr(access,'r')) {
        if(!files.count(name)){errno=ENOENT;return nullptr;}
        auto s=std::make_unique<Stream>();s->path=name;
        FILE* f=reinterpret_cast<FILE*>(s.get());live.emplace(f,std::move(s));return f;
    }
    if(std::strchr(access,'x') && files.count(name)){errno=EEXIST;return nullptr;}
    files[name].clear();auto s=std::make_unique<Stream>();s->path=name;
    FILE* f=reinterpret_cast<FILE*>(s.get());live.emplace(f,std::move(s));return f;
}
size_t png_read(void* data,size_t size,size_t count,FILE* f){
    std::lock_guard lk(mu);auto& s=*live.at(f);auto& in=files.at(s.path);
    size_t n=std::min(size*count,in.size()-s.offset);std::memcpy(data,in.data()+s.offset,n);s.offset+=n;return size?n/size:0;
}
int png_ferror(FILE*){return 0;}
size_t png_write(const void* data,size_t size,size_t count,FILE* f){
    std::lock_guard lk(mu);auto& out=files.at(live.at(f)->path);writes++;
    const bool fail=(fail_write && writes==fail_write);
    size_t n=size*count;if(fail && n)n--;
    auto p=static_cast<const uint8_t*>(data);out.insert(out.end(),p,p+n);
    if(fail){errno=ENOSPC;return size?n/size:0;}return count;
}
int png_close(FILE* f){std::lock_guard lk(mu);need(live.erase(f)==1,"exactly one close per owned stream");closes++;if(mode=="close-failure"){errno=ENOSPC;return EOF;}return 0;}
int png_remove(const char* path){std::lock_guard lk(mu);if(mode=="cleanup-failure"){errno=EACCES;return -1;}if(!files.erase(path)){errno=ENOENT;return -1;}return 0;}
int png_rename(const char* from,const char* to){
    std::lock_guard lk(mu);if(mode=="publish-failure"){errno=EACCES;return -1;}
    files[to]=std::move(files.at(from));files.erase(from);return 0;
}
[[maybe_unused]] int png_link(const char* from,const char* to){
    std::lock_guard lk(mu);if(mode=="fallback"){errno=EOPNOTSUPP;return -1;}if(files.count(to)){errno=EEXIST;return -1;}
    files[to]=files.at(from);return 0;
}
[[maybe_unused]] long png_syscall(long, int, const char* from, int, const char* to, unsigned) {
    std::lock_guard lk(mu);
    if(mode=="fallback"){errno=EOPNOTSUPP;return -1;}
    if(files.count(to)){errno=EEXIST;return -1;}
    files[to]=std::move(files.at(from));files.erase(from);return 0;
}
#ifndef MOVEFILE_REPLACE_EXISTING
#define MOVEFILE_REPLACE_EXISTING 1
#endif
#ifndef ERROR_FILE_EXISTS
#define ERROR_FILE_EXISTS 80
#endif
#ifndef ERROR_ALREADY_EXISTS
#define ERROR_ALREADY_EXISTS 183
#endif
thread_local unsigned move_error=0;
[[maybe_unused]] int png_move(const char* from,const char* to,unsigned flags){
    std::lock_guard lk(mu);
    if(mode=="publish-failure"){move_error=5;return 0;}
    if(!(flags&MOVEFILE_REPLACE_EXISTING) && files.count(to)){move_error=ERROR_ALREADY_EXISTS;return 0;}
    files[to]=std::move(files.at(from));files.erase(from);return 1;
}
[[maybe_unused]] unsigned png_last_error(){return move_error;}
[[maybe_unused]] unsigned long png_long_path(const char*, char*, unsigned long){return 0;}
#define fopen png_open
#define fwrite png_write
#define fread png_read
#define ferror png_ferror
#define fclose png_close
#define remove png_remove
#define rename png_rename
#define link png_link
#define syscall png_syscall
#define MoveFileExA png_move
#define GetLastError png_last_error
#define GetLongPathNameA png_long_path
bool write_png(const char*, const uint8_t*, uint32_t, uint32_t, bool* = nullptr, std::string* = nullptr);
/* PNG */
const uint32_t kShotW=257,kShotH=251;
struct ShotAsk { std::string path; void (*done)(void*, int64_t, int, const char*); void* ctx; };
/* SHOT */
#undef fopen
#undef fwrite
#undef fread
#undef ferror
#undef fclose
#undef remove
#undef rename
#undef link
#undef syscall
#undef MoveFileExA
#undef GetLastError
#undef GetLongPathNameA
/* ANNOUNCE */
struct Reply { int ok = -1; std::string scene; };
static void reply(void* ctx, int64_t, int ok, const char* scene){auto* r=static_cast<Reply*>(ctx);r->ok=ok;r->scene=scene?scene:"";}
static std::vector<uint8_t> pixels(unsigned seed){
    std::vector<uint8_t> out(size_t(kShotW)*kShotH*4);
    for(size_t i=0;i<out.size();i+=4){out[i]=uint8_t(seed);out[i+1]=73;out[i+2]=211;out[i+3]=127;}
    return out;
}
static bool saved(const std::string& path,unsigned seed){auto rgba=pixels(seed);return write_png(path.c_str(),rgba.data(),kShotW,kShotH);}
static void emit(const char* directory){
    unsigned n=0;
    for(auto& [name,data]:files)if(name.ends_with(".png") && data!=previous){
        const std::string path=std::string(directory)+"/"+std::to_string(n++)+".png";
        FILE* f=std::fopen(path.c_str(),"wb");need(f!=nullptr,"fixture output open");need(std::fwrite(data.data(),1,data.size(),f)==data.size(),"fixture output write");need(std::fclose(f)==0,"fixture output close");
    }
}
int main(int argc,char**argv){
    need(argc==3,"mode/output directory");mode=argv[1];const std::string target="capture.png";files[target]=previous;
    if(mode.starts_with("write-"))fail_write=unsigned(std::atoi(mode.c_str()+6));
    if(mode=="cleanup-failure" || mode=="announce-failure")fail_write=1;
    if(mode=="bounded-report"){
        mode="open-failure";for(int i=0;i<30;i++)need(!saved(target,17),"every failed capture returns false");
        need(!messages.empty() && messages.size()<=8,"failure diagnostics remain bounded");
        need(files[target]==previous && live.empty(),"repeated failure preserves prior capture and handles");
        mode="healthy";need(saved(target,19),"capture still recovers after report limit");emit(argv[2]);return 0;
    }
    if(mode=="invalid"){
        uint8_t one[4]{};
        need(!write_png(target.c_str(),one,0,1),"zero width rejected");
        need(!write_png(target.c_str(),one,UINT32_MAX,1),"PNG width limit rejected");
        need(!write_png(target.c_str(),one,1000000,1000000),"oversized IDAT rejected before source access");
        need(!write_png(nullptr,one,1,1) && !write_png("",one,1,1) && !write_png(target.c_str(),nullptr,1,1),"missing input/path rejected");
        need(files.size()==1 && files[target]==previous && !writes && !closes,"invalid input leaves destination untouched");return 0;
    }
    if(mode=="no-replace"){
        auto rgba=pixels(17);bool collision=false;
        need(!write_png(target.c_str(),rgba.data(),kShotW,kShotH,&collision) && collision,"existing destination reported");
        need(files[target]==previous && files.size()==1,"collision preserves destination and removes temporary");
        collision=true;
        need(write_png("new.png",rgba.data(),kShotW,kShotH,&collision) && !collision,"new destination published");
        need(files.size()==2 && live.empty(),"successful publication removes temporary");emit(argv[2]);return 0;
    }
    if(mode=="fallback"){
        auto rgba=pixels(17);bool collision=false;std::string scene;
        files["longshot-scene-0.png"]=previous;
        need(write_png("longshot-scene",rgba.data(),kShotW,kShotH,&collision,&scene),"copy fallback publishes");
        need(scene=="longshot-scene-1.png" && files["longshot-scene-0.png"]==previous,"fallback preserves occupied name");
        need(files.size()==3 && live.empty(),"fallback removes temporary and closes streams");emit(argv[2]);return 0;
    }
    if(mode=="companion"){
        for(unsigned i=0;i<100;i++) files["longshot-scene-"+std::to_string(i)+".png"]=previous;
        auto px=std::make_shared<std::vector<uint8_t>>(pixels(17));
        const size_t bytes=px->size();auto annotated=*px;px->insert(px->end(),annotated.begin(),annotated.end());
        Reply first;finish_shot(px,{target,reply,&first},1,bytes);
        need(first.ok==1 && first.scene=="longshot-scene-100.png","companion skips occupied names");
        need(closes==2,"companion is encoded once despite collisions");
        auto saved_scene=files[first.scene];
        Reply second;finish_shot(px,{first.scene,reply,&second},2,bytes);
        need(second.ok==0 && files[first.scene]==saved_scene,"later primary cannot replace companion");
        need(!files.count("longshot-scene-101.png"),"failed primary cleans up its companion");
        emit(argv[2]);return 0;
    }
    if(mode=="parallel" || mode=="same-target"){
        std::atomic<unsigned> ready{0};std::atomic<bool> go{false};std::vector<std::thread> workers;
        for(unsigned i=1;i<=12;i++)workers.emplace_back([&,i]{ready++;while(!go.load())std::this_thread::yield();need(saved(mode=="same-target"?target:std::to_string(i)+".png",i),"concurrent capture succeeds");});
        while(ready.load()!=12)std::this_thread::yield();
        go=true;
        for(auto& t:workers)t.join();
        need(live.empty(),"parallel files all closed");emit(argv[2]);return 0;
    }
    if(mode=="collisions" || mode=="collision-limit"){
        unsigned count=mode=="collisions"?3:128;
        for(unsigned i=0;i<count;i++)files[target+".part."+std::to_string(i)]=previous;
        bool ok=saved(target,17);need(ok==(mode=="collisions"),"bounded exclusive creation");
        for(unsigned i=0;i<count;i++)need(files[target+".part."+std::to_string(i)]==previous,"foreign collision preserved");
        if(!ok){need(files[target]==previous,"collision failure preserves target");mode="healthy";need(saved(target,19),"next capture retries after collisions");}
        emit(argv[2]);return 0;
    }
    if(mode=="announce-failure" || mode=="announce-success"){
        auto px=std::make_shared<std::vector<uint8_t>>(pixels(17));announce(px,target,1);
        bool success=mode=="announce-success";
        unsigned said=0;for(auto& m:messages)said+=m.find("written to")!=std::string::npos;
        need(said==(success?1u:0u),"success announcement matches actual publication");
        need(success || files[target]==previous,"failed announced capture preserves target");emit(argv[2]);return 0;
    }
    const bool healthy=mode=="healthy";
    bool ok=saved(target,17);need(ok==healthy,"publication status reflects write/close/replace result");
    need(live.empty(),"all file handles closed on success and failure");
    if(!healthy){
        need(files[target]==previous,"failed capture preserves previous complete file");
        need(!messages.empty() && messages.back().find("capture.png")!=std::string::npos,"failure identifies capture path");
        need(files.size()==(mode=="cleanup-failure"?2u:1u),"only owned incomplete temporary may remain on cleanup failure");
        if(mode=="cleanup-failure")return 0;
        mode="healthy";fail_write=0;need(saved(target,19),"subsequent capture recovers without disabling output");
    }
    emit(argv[2]);return 0;
}
