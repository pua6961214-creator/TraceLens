package dev.tracelens;

import java.nio.file.*;
import java.io.*;
import java.util.*;
import java.util.function.*;
import com.google.gson.JsonObject;
import static dev.tracelens.Agent.*;

/** The service sends source as data. Neither the model nor the HTTP client controls process arguments. */
final class Repair {
    static final Path QUEUE=Path.of(System.getenv().getOrDefault("TL_REPAIR_QUEUE","data/repair-queue")).toAbsolutePath();
    static final int MAX=3;
    record Result(String status,String output,long ms){}
    record Check(int attempt,String status,String output,long ms,String expected){}
    record Edit(int line,String replacement,String model,String reason,boolean fallback){}
    record Patch(int attempt,String model,String reason,String before,String after,String source,int line){}
    final Sample sample;
    final List<Step> trace;
    final Recorder recorder;
    final BiFunction<String,String,Result> verify;
    final BiFunction<String,Object,JsonObject> propose;

    static boolean ready(){
        try{
            return Files.isWritable(QUEUE)&&Math.abs(System.currentTimeMillis()-
                    Files.getLastModifiedTime(QUEUE.resolve("worker.heartbeat")).toMillis())<30000;
        }catch(IOException ex){return false;}
    }
    static Result runIsolated(String source,String expected){
        if(!ready())throw new IllegalStateException("Docker 验证器离线，请检查 repair-start.ps1");
        String id=UUID.randomUUID().toString();
        Path tmp=QUEUE.resolve(id+".tmp"),req=QUEUE.resolve(id+".request.json"),out=QUEUE.resolve(id+".result.json");
        try{
            Files.writeString(tmp,JSON.toJson(Map.of("source",source,"expected",expected)),StandardOpenOption.CREATE_NEW);
            Files.move(tmp,req,StandardCopyOption.ATOMIC_MOVE);
            long deadline=System.nanoTime()+65_000_000_000L;
            while(System.nanoTime()<deadline){
                if(Files.isRegularFile(out,LinkOption.NOFOLLOW_LINKS)&&Files.size(out)<60000)
                    return JSON.fromJson(Files.readString(out),Result.class);
                Thread.sleep(160);
            }
            throw new IllegalStateException("隔离验证器未按时响应，未确认通过");
        }catch(IOException e){throw new IllegalStateException("隔离验证队列不可用",e);}
        catch(InterruptedException e){Thread.currentThread().interrupt();throw new IllegalStateException("已中断验证",e);}
        finally{for(var p:List.of(tmp,req,out))try{Files.deleteIfExists(p);}catch(IOException ignored){}}
    }
    Repair(Sample sample,List<Step> saved,Recorder recorder){
        this(sample,saved,recorder,Repair::runIsolated,DuetPlanner::post);
    }
    Repair(Sample sample,List<Step> saved,Recorder recorder,BiFunction<String,String,Result> verify,
           BiFunction<String,Object,JsonObject> propose){
        this.sample=sample;this.trace=new ArrayList<>(saved);this.recorder=recorder;
        this.verify=verify;this.propose=propose;
    }
    void record(String name,String detail){
        trace.add(new Step(name,detail));
        recorder.record(name,detail,List.copyOf(trace));
    }
    static Patch apply(String source,Edit e,int attempt,String expected){
        String[] lines=source.split("\n",-1);
        if(e==null||e.line()<1||e.line()>lines.length||e.replacement()==null||e.replacement().length()>640||
                e.replacement().isBlank()||e.replacement().contains("\r")||e.replacement().contains("\n"))
            throw new IllegalArgumentException("建议修改行越界或不是单行补丁");
        String before=lines[e.line()-1],after=e.replacement();
        if(before.strip().equals(after.strip())||after.contains("System.exit(")||after.contains("Runtime.getRuntime("))
            throw new IllegalArgumentException("补丁未改变代码或试图提前退出");
        // Do not accept obvious replacements of the caller with literal expected output.
        String literal=after.replaceAll("\\s+","");
        String goal=expected.replaceAll("\\s+","");
        if((literal.contains("print("+goal+")")||literal.contains("println("+goal+")")||
                literal.contains("print(\""+goal+"\")")||literal.contains("println(\""+goal+"\")"))&&!before.equals(after))
            throw new IllegalArgumentException("补丁直接打印预期输出，需修正实际逻辑");
        lines[e.line()-1]=after;
        String next=String.join("\n",lines);
        if(next.length()>16000)throw new IllegalArgumentException("补丁超出源码大小限制");
        return new Patch(attempt,e.model(),e.reason(),before,after,next,e.line());
    }
    Report run(){
        long start=System.nanoTime();
        String source=sample.log().replace("\r\n","\n").replace('\r','\n');
        String expected=sample.tests();
        Check last=null;
        int count=0,tries=0;
        var tried=new HashSet<String>();tried.add(source);
        String prior="";
        for(var step:List.copyOf(trace)){
            switch(step.action()){
                case "sandbox" -> last=JSON.fromJson(step.result(),Check.class);
                case "patch" -> {
                    Patch patch=JSON.fromJson(step.result(),Patch.class);
                    count=patch.attempt();tries++;source=patch.source();tried.add(source);
                    prior=patch.before()+" → "+patch.after();
                }
                case "rejected" -> {tries++;prior=step.result();}
            }
        }
        String stop;
        while(true){
            if(last==null||last.attempt()<count){
                record("strategy",count==0?"在无网络的临时容器编译原始 Main.java，执行并比较输出":
                        "第 "+count+" 个补丁 · 在新容器重新编译并验证原断言");
                var r=verify.apply(source,expected);
                last=new Check(count,r.status(),r.output(),r.ms(),expected);
                record("sandbox",JSON.toJson(last));
            }
            if("infra_error".equals(last.status()))throw new IllegalStateException("Docker 运行环境异常，请新建验证任务");
            if("passed".equals(last.status())){
                stop=count==0?"原始程序已通过本次断言，未修改代码。":"补丁已重新编译，运行结果与预期一致。";break;
            }
            if("timeout".equals(last.status())){stop="执行超时，已停止自动修复。";break;}
            if(tries>=MAX){stop="已用完三次修改机会，仍未通过。";break;}
            record("strategy","第 "+(tries+1)+" 次规划 · 根据 "+last.status()+" 及最近一次反馈定位单行修改");
            Edit edit;
            try{
                edit=JSON.fromJson(propose.apply("/patch",Map.of("source",source,"expected",expected,
                        "output",last.output(),"status",last.status(),"prior",prior)),Edit.class);
            }catch(IllegalStateException ex){
                record("rejected","模型未给出可解析的单行补丁，保持原代码。");
                stop="当前模型无法生成有效修改，保留最后一次验证结果。";break;
            }
            record("route","生成补丁 · "+edit.model()+(edit.fallback()?" · 备用路由":""));
            tries++;
            try{
                Patch patch=apply(source,edit,count+1,expected);
                if(!tried.add(patch.source()))throw new IllegalArgumentException("与已验证版本重复");
                record("patch",JSON.toJson(patch));
                count++;source=patch.source();prior=patch.before()+" → "+patch.after();
            }catch(IllegalArgumentException e){
                prior=e.getMessage()+"。此前建议为 "+edit.replacement();record("rejected",prior);
            }
        }
        boolean passed="passed".equals(last.status());
        record("strategy",stop);
        var evidence=new LinkedHashMap<String,String>();
        for(var s:trace)if(s.action().equals("sandbox")){
            var c=JSON.fromJson(s.result(),Check.class);
            evidence.put("V"+c.attempt(),c.status()+" · "+c.output());
        }
        var finding=new Finding(passed?"fixed":"unresolved",stop,List.copyOf(evidence.keySet()),
                passed?"检查变更并补充边界用例。一次输出匹配不能证明全部逻辑正确。":"对照编译器输出或实际结果，检查输入和预期输出。");
        return new Report(finding,evidence,"每个版本均在单独的隔离环境验证。仅处理源码副本，未写入原项目。",null,(System.nanoTime()-start)/1_000_000);
    }
}
