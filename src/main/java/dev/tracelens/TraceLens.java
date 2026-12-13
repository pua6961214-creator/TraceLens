package dev.tracelens;

import java.nio.file.*;
import java.nio.channels.*;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicLong;
import java.util.stream.IntStream;
import org.springframework.boot.*;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.http.*;
import org.springframework.http.codec.ServerSentEvent;
import org.springframework.web.bind.annotation.*;
import org.springframework.web.server.*;
import org.springframework.core.io.ClassPathResource;
import jakarta.annotation.PreDestroy;
import reactor.core.publisher.*;
import reactor.core.scheduler.Schedulers;
import static dev.tracelens.Agent.*;

@SpringBootApplication
@RestController
@RequestMapping("/api")
public class TraceLens implements ApplicationRunner {
    private final Path data=Path.of(System.getProperty("tracelens.data","data")).toAbsolutePath();
    private final Store store;
    private final Memory memory;
    private final ClusterBus bus;
    private final String node=System.getenv().getOrDefault("TL_NODE","local");
    private final long lease=Long.parseLong(System.getenv().getOrDefault("TL_LEASE_MS","15000"));
    private final ScheduledExecutorService timers=Executors.newScheduledThreadPool(2);
    private final FileChannel lock;
    private final ScheduledExecutorService pool=Executors.newScheduledThreadPool(2);
    private static final org.slf4j.Logger LOG=org.slf4j.LoggerFactory.getLogger(TraceLens.class);
    public static void main(String[] args){ SpringApplication.run(TraceLens.class,args); }
    public TraceLens()throws Exception{
        Files.createDirectories(data.resolve("runs"));
        lock=FileChannel.open(data.resolve("server.lock"),StandardOpenOption.CREATE,StandardOpenOption.WRITE);
        if(lock.tryLock()==null)throw new IllegalStateException("该数据目录已有运行中的服务");
        String jdbc=System.getenv("TL_MYSQL_URL");
        if(jdbc!=null&&!jdbc.isBlank()){
            if(lease<6000||lease>600000)throw new IllegalArgumentException("Invalid lease");
            store=new Store(jdbc,System.getenv("TL_MYSQL_USER"),System.getenv("TL_MYSQL_PASSWORD"),node,lease);
            bus=new ClusterBus(node);
        }else{
            bus=null;
            store=new Store(data.resolve("tracelens.db"),Clock.systemUTC());
        }
        memory=new Memory(store);
    }
    @Override public void run(ApplicationArguments args){
        store.recoverLocal();
        if(bus!=null)timers.scheduleWithFixedDelay(bus::heartbeat,2,3,TimeUnit.SECONDS);
        for(int i=0;i<2;i++)pool.scheduleWithFixedDelay(this::work,100,bus==null?250:50,TimeUnit.MILLISECONDS);
    }
    @PreDestroy public void stop()throws Exception{
        timers.shutdownNow();pool.shutdownNow();
        pool.awaitTermination(3,TimeUnit.SECONDS);
        if(bus!=null)bus.close();store.close();lock.close();
    }
    private void work(){
        try{
            if(bus!=null)bus.await();
            if(pool.isShutdown())return;
            Store.Work w=store.claim();
            if(w==null)return;
            ScheduledFuture<?> heartbeat=bus==null?null:timers.scheduleAtFixedRate(()->{
                try{store.renew(w);}catch(Exception e){LOG.warn("Lease renewal failed for {}",w.id());}
            },lease/3,lease/3,TimeUnit.MILLISECONDS);
            try{
                var dir=data.resolve("runs").resolve(w.id());
                Files.createDirectories(dir);
                Recorder recorder=(a,d,c)->store.record(w,a,d,c);
                Report report=w.mode().equals("repair")?new Repair(w.sample(),w.checkpoint(),recorder).run():
                        new Agent(w.sample(),w.id(),w.mode(),dir,w.checkpoint(),recorder,memory).run();
                store.complete(w,report,null);
            }catch(Store.Superseded ignored){
                // The job was paused, cancelled, or a newer attempt owns it.
            }catch(Exception|LinkageError ex){
                if(pool.isShutdown())return;
                LOG.error("Execution failure {}",w.id(),ex);
                String fallback="执行失败，请核查服务日志及模型可用性";
                String reason=ex instanceof IllegalStateException && ex.getMessage()!=null?ex.getMessage():fallback;
                store.complete(w,null,reason.substring(0,Math.min(reason.length(),220)));
            }finally{if(heartbeat!=null)heartbeat.cancel(false);}
        }catch(InterruptedException interrupted){Thread.currentThread().interrupt();}
        catch(Exception ex){LOG.error("Queue failure",ex);}
    }
    static Sample fixture(int n){
        if(n<0||n>12)throw new ResponseStatusException(HttpStatus.NOT_FOUND);
        try(var in=new ClassPathResource("cases/%02d.json".formatted(n)).getInputStream()){
            return JSON.fromJson(new String(in.readAllBytes(),java.nio.charset.StandardCharsets.UTF_8),Sample.class);
        }catch(Exception e){throw new IllegalStateException(e);}
    }
    @GetMapping("/health") public Mono<Map<String,Object>> health(){
        return Mono.fromCallable(()->{
            var service=DuetPlanner.status();
            boolean primary=Knowledge.ready();
            var status=new LinkedHashMap<>(Map.<String,Object>of("status","UP","duet",service.has("service"),"qwen",primary,
                    "council",primary&&service.has("council")&&service.get("council").getAsBoolean(),
                    "runtime","AgentScope Harness 2.0.5","workers",2,"node",node,"storage",store.shared()?"MySQL":"SQLite","redis",bus==null?"OFF":bus.status()));
            boolean strong=service.has("strong")&&service.get("strong").getAsBoolean();
            boolean pilot=service.has("strong")&&(primary||strong);
            status.put("pilot",pilot);
            status.put("strong",strong);
            status.put("repair",pilot&&Repair.ready());
            status.put("embedding",memory.vectorReady());
            status.put("primaryName",strong?service.get("primaryName").getAsString():"Qwen2.5-Coder 1.5B");
            status.put("peerName",strong&&primary?"Qwen2.5-Coder 1.5B":
                    service.has("council")&&service.get("council").getAsBoolean()?"Qwen2.5 0.5B":"单模型降级");
            return (Map<String,Object>)status;
        })
                .subscribeOn(Schedulers.boundedElastic());
    }
    record NewNote(String title,String body,String jobId){}
    record Question(String question,Integer expectedCount){}
    @GetMapping("/retrieval") public Mono<List<Memory.Match>> retrieval(@RequestParam String q){
        if(q.isBlank()||q.length()>600)throw new ResponseStatusException(HttpStatus.BAD_REQUEST);
        return Mono.fromCallable(()->memory.retrieve(q,12)).subscribeOn(Schedulers.boundedElastic());
    }
    @GetMapping("/notes") public Mono<List<Memory.Note>> notes(@RequestParam(defaultValue="")String q){
        return Mono.fromCallable(()->memory.search(q,100)).subscribeOn(Schedulers.boundedElastic());
    }
    @PostMapping(value="/notes",consumes=MediaType.APPLICATION_JSON_VALUE)
    public Mono<Memory.Note> saveNote(@RequestBody NewNote note){
        return Mono.fromCallable(()->memory.save(note.title(),note.body(),note.jobId())).subscribeOn(Schedulers.boundedElastic());
    }
    @DeleteMapping("/notes/{id}") @ResponseStatus(HttpStatus.NO_CONTENT)
    public Mono<Void> deleteNote(@PathVariable String id){
        return Mono.<Void>fromRunnable(()->memory.delete(id)).subscribeOn(Schedulers.boundedElastic());
    }
    @GetMapping("/jobs/{id}/chat") public Mono<List<Memory.Turn>> chat(@PathVariable String id){
        return Mono.fromCallable(()->memory.turns(id)).subscribeOn(Schedulers.boundedElastic());
    }
    @PostMapping(value="/jobs/{id}/chat",consumes=MediaType.APPLICATION_JSON_VALUE)
    public Mono<Memory.Turn> ask(@PathVariable String id,@RequestBody Question input){
        if(input.question()==null || input.question().isBlank() || input.question().length()>2000 ||
           input.expectedCount()==null || input.expectedCount()<0)
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"请检查问题长度和对话版本");
        return Mono.fromCallable(()->{
            var job=store.get(id);
            if(!"SUCCEEDED".equals(job.status())||job.report()==null||job.mode().equals("repair"))
                throw new ResponseStatusException(HttpStatus.CONFLICT,"仅支持追问已完成的任务");
            var history=memory.turns(id);
            if((history.isEmpty()?0:history.getLast().number())!=input.expectedCount())
                throw new ResponseStatusException(HttpStatus.CONFLICT,"对话已更新，请重新加载");
            var report=job.report();
            // Include immediate context for cited changes, particularly the replacement
            // belonging to a deleted declaration. Do not expose other tasks' material.
            var cited=new LinkedHashMap<>(report.evidence());
            if(cited.keySet().stream().anyMatch(ref->ref.startsWith("D"))){
                var wanted=new HashSet<String>();
                for(String key:cited.keySet())if(key.matches("D[0-9]+")){
                    int n=Integer.parseInt(key.substring(1));wanted.add("D"+(n-1));wanted.add("D"+(n+1));
                }
                for(var e:store.events(id,0))if(e.name().equals("read_diff"))
                    for(var line:e.detail().split("\n")){
                        int at=line.indexOf(" | ");
                        if(at>0 && wanted.contains(line.substring(0,at)))cited.putIfAbsent(line.substring(0,at),line.substring(at+3));
                    }
            }
            var query=input.question()+" "+job.title()+" "+String.join(" ",report.evidence().values());
            var notes=CouncilPlanner.recall(memory,query);
            var context=history.stream()
                    .map(t->Map.of("question",t.question(),"answer",t.answer())).toList();
            var sources=new ArrayList<>(cited.keySet().stream().limit(12).toList());
            notes.forEach(n->sources.add("知识 · "+n.title()));
            String answer;
            try{
                var response=DuetPlanner.post("/followup",Map.of("question",input.question(),"history",context,
                        "evidence",cited,"finding",report.finding(),"knowledge",notes));
                answer=response.get("answer").getAsString();
                sources.add(response.get("model").getAsString()+(response.get("fallback").getAsBoolean()?"（备用）":""));
                if(response.get("compressed").getAsBoolean())sources.add("较早对话摘要");
            }catch(IllegalStateException ex){
                throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"对话模型暂不可用，请稍后重试",ex);
            }
            return memory.append(id,input.question(),answer,sources,input.expectedCount());
        }).subscribeOn(Schedulers.boundedElastic());
    }
    @GetMapping("/samples") public List<Sample> samples(){return IntStream.rangeClosed(0,12).mapToObj(TraceLens::fixture).toList();}
    @GetMapping("/jobs") public Mono<List<Store.Job>> jobs(){return Mono.fromCallable(store::list).subscribeOn(Schedulers.boundedElastic());}
    @GetMapping("/jobs/{id}") public Mono<Store.Job> job(@PathVariable String id){
        return Mono.fromCallable(()->store.get(id)).subscribeOn(Schedulers.boundedElastic());
    }
    @PostMapping(value="/jobs",consumes=MediaType.APPLICATION_JSON_VALUE)
    public Mono<Store.Job> submit(@RequestHeader(value="Idempotency-Key",required=false) String key,
            @RequestParam(defaultValue="rules") String mode,@RequestBody Sample sample){
        String delivery=key==null?UUID.randomUUID().toString():key;
        if(!delivery.matches("[A-Za-z0-9_:.\\-]{1,128}")||!Set.of("qwen","rules","ollama","agent","duet","council","pilot","repair").contains(mode)
               ||sample.log()==null||sample.log().isBlank()||sample.title()==null||sample.title().isBlank()||sample.title().length()>160)
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"请检查标题、构建日志、模式及投递号");
        if(mode.equals("repair")){
            if(sample.log().length()>16000 || sample.tests()==null || sample.tests().length()>2000 ||
                    (sample.diff()!=null&&!sample.diff().isBlank()))
                throw new ResponseStatusException(HttpStatus.BAD_REQUEST,"请提交单文件 Main.java 和预期输出");
            if(!Repair.ready())throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE,"Docker 验证器离线");
        }
        if(JSON.toJson(sample).length()>1_000_000)throw new ResponseStatusException(HttpStatus.PAYLOAD_TOO_LARGE);
        return Mono.fromCallable(()->{String id=store.submit(delivery,sample,mode);var job=store.get(id);if(bus!=null&&job.status().equals("QUEUED"))bus.signal(id);return job;}).subscribeOn(Schedulers.boundedElastic());
    }
    @PostMapping("/jobs/{id}/{action}")
    public Mono<Store.Job> control(@PathVariable String id,@PathVariable String action){
        return Mono.fromCallable(()->{store.control(id,action);if(bus!=null)bus.signal(id);return store.get(id);}).subscribeOn(Schedulers.boundedElastic());
    }
    @GetMapping("/jobs/{id}/history")
    public Mono<List<Store.Event>> history(@PathVariable String id,@RequestParam(defaultValue="0")long after){
        return Mono.fromCallable(()->{store.get(id);return store.events(id,after);}).subscribeOn(Schedulers.boundedElastic());
    }
    @GetMapping(value="/jobs/{id}/events",produces=MediaType.TEXT_EVENT_STREAM_VALUE)
    public Flux<ServerSentEvent<Store.Event>> stream(@PathVariable String id,
            @RequestHeader(value="Last-Event-ID",required=false)Long last,@RequestParam(defaultValue="0")long after){
        var cursor=new AtomicLong(last==null?after:last);
        return job(id).flatMapMany(j->Flux.interval(Duration.ZERO,Duration.ofMillis(300)).onBackpressureDrop()
            .concatMap(t->Mono.fromCallable(()->store.events(id,cursor.get())).subscribeOn(Schedulers.boundedElastic()))
            .flatMapIterable(list->list)
            .doOnNext(e->cursor.set(e.seq()))
            .takeUntil(e->Set.of("done","failed","cancel","pause").contains(e.name()))
            .map(e->ServerSentEvent.builder(e).id(Long.toString(e.seq())).build()));
    }
}
