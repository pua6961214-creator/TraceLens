package dev.tracelens;

import java.sql.*;
import com.zaxxer.hikari.*;
import java.nio.file.*;
import java.time.*;
import java.util.*;
import static dev.tracelens.Agent.*;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;

/** MySQL coordinates replicas via row locks. SQLite serializes local transactions.
 * Attempts are fencing tokens: a worker that lost its lease cannot commit. */
public final class Store implements AutoCloseable {
    public record Job(String id,String title,String status,String mode,long created,long updated,int attempt,String error,Report report) {}
    public record Event(long seq,int attempt,String name,String detail,long time){}
    record Work(String id,int attempt,Sample sample,String mode,List<Step> checkpoint) {}
    private Connection db;
    private final HikariDataSource pool;
    private final String node;
    private final long leaseMillis;
    private long serverTime;
    boolean shared(){return pool!=null;}
    private final Clock clock;
    static final long LEASE=240_000L;
    long now(){return shared()?serverTime:clock.millis();}

    Store(String jdbc,String username,String password,String node,long leaseMillis){
        this.clock=Clock.systemUTC();
        this.node=node;
        this.leaseMillis=leaseMillis;
        var cfg=new HikariConfig();
        cfg.setJdbcUrl(jdbc);
        cfg.setUsername(username);
        cfg.setPassword(password);
        cfg.setMinimumIdle(1);
        cfg.setMaximumPoolSize(2);
        cfg.setConnectionTimeout(5000);
        cfg.setTransactionIsolation("TRANSACTION_READ_COMMITTED");
        cfg.setInitializationFailTimeout(30000);
        pool=new HikariDataSource(cfg);
        tx(()->{
            try(var st=db.createStatement()){
                st.execute("""
                    CREATE TABLE IF NOT EXISTS jobs(
                     id CHAR(36) PRIMARY KEY, delivery VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL UNIQUE,
                     title VARCHAR(200), mode VARCHAR(20), sample MEDIUMTEXT, status VARCHAR(16) NOT NULL,
                     created BIGINT, updated BIGINT, attempt INT NOT NULL DEFAULT 0, lease BIGINT NOT NULL DEFAULT 0,
                     checkpoint MEDIUMTEXT, report MEDIUMTEXT, error TEXT,
                     INDEX pending(status,lease,created)) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                    """);
                st.execute("""
                    CREATE TABLE IF NOT EXISTS events(
                     seq BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY, id CHAR(36) NOT NULL, attempt INT,
                     name VARCHAR(40), detail MEDIUMTEXT, time BIGINT, INDEX history(id,seq))
                     ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                    """);
            }
            return null;
        });
    }

    Store(Path file,Clock clock)throws Exception{
        this.clock=clock;
        pool=null;node="local";leaseMillis=LEASE;
        Files.createDirectories(file.toAbsolutePath().getParent());
        db=DriverManager.getConnection("jdbc:sqlite:"+file.toAbsolutePath());
        try(var s=db.createStatement()){
            s.execute("PRAGMA journal_mode=WAL");
            s.execute("PRAGMA busy_timeout=5000");
            s.execute("CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, delivery TEXT UNIQUE NOT NULL,title TEXT,mode TEXT,sample TEXT,status TEXT,created INTEGER,updated INTEGER,attempt INTEGER DEFAULT 0,lease INTEGER DEFAULT 0, checkpoint TEXT DEFAULT '[]', report TEXT,error TEXT)");
            s.execute("CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT,attempt INTEGER,name TEXT,detail TEXT,time INTEGER)");
            s.execute("CREATE INDEX IF NOT EXISTS history ON events(id,seq)");
            s.execute("CREATE INDEX IF NOT EXISTS pending ON jobs(status,created)");
        }
    }
    interface Operation<T>{T run() throws SQLException;}
    synchronized <T>T tx(Operation<T> op){
        try{
            if(shared())db=pool.getConnection();
            db.setAutoCommit(false);
            try{
                if(shared())try(var q=db.createStatement();var r=q.executeQuery("SELECT UNIX_TIMESTAMP(CURRENT_TIMESTAMP(3))*1000")){
                    r.next();serverTime=r.getLong(1);
                }
                T value=op.run();db.commit();return value;
            }
            catch(SQLException|RuntimeException e){db.rollback();throw e;}
            finally{if(!shared())db.setAutoCommit(true);}
        }catch(SQLException e){throw new IllegalStateException("任务事务失败",e);}
        finally{
            if(shared()&&db!=null){
                try{db.close();}catch(SQLException e){throw new IllegalStateException(e);}
                finally{db=null;}
            }
        }
    }
    PreparedStatement query(String sql,Object... args)throws SQLException{
        var s=db.prepareStatement(sql);
        for(int i=0;i<args.length;i++)s.setObject(i+1,args[i]);
        return s;
    }
    int write(String sql,Object... args)throws SQLException{
        try(var s=query(sql,args)){return s.executeUpdate();}
    }
    private void append(String id,int attempt,String name,String detail)throws SQLException{
        write("INSERT INTO events(id,attempt,name,detail,time) VALUES(?,?,?,?,?)",id,attempt,name,detail,now());
    }
    String submit(String delivery,Sample data,String mode){
        return tx(()->{
            String id=UUID.randomUUID().toString(), raw=JSON.toJson(data);
            int n;
            try{
                n=write("INSERT INTO jobs(id,delivery,title,mode,sample,status,created,updated,checkpoint) VALUES(?,?,?,?,?,'QUEUED',?,?,'[]')"+
                        (shared()?"":" ON CONFLICT(delivery) DO NOTHING"),id,delivery,data.title(),mode,raw,now(),now());
            }catch(SQLException e){
                if(!shared()||e.getErrorCode()!=1062)throw e;
                n=0;
            }
            if(n==1){append(id,0,"queue","已接收构建材料");return id;}
            try(var s=query("SELECT id,sample,mode FROM jobs WHERE delivery=?",delivery);var r=s.executeQuery()){
                if(!r.next()||!raw.equals(r.getString("sample"))||!mode.equals(r.getString("mode")))
                    throw new ResponseStatusException(HttpStatus.CONFLICT,"同一投递号的内容不一致");
                return r.getString("id");
            }
        });
    }
    Work claim(){
        return tx(()->{
            try(var s=query("SELECT * FROM jobs WHERE status='QUEUED' OR (status='RUNNING' AND lease<=?) ORDER BY created,id LIMIT 1"+(shared()?" FOR UPDATE SKIP LOCKED":""),now());var r=s.executeQuery()){
                if(!r.next())return null;
                String id=r.getString("id");
                int attempt=r.getInt("attempt")+1;
                boolean stale=r.getString("status").equals("RUNNING");
                if(stale&&attempt>3){
                    write("UPDATE jobs SET status='FAILED',error='连续三次执行超时',updated=? WHERE id=?",now(),id);
                    append(id,attempt-1,"failed","已达到自动恢复上限");return null;
                }
                int n=write("UPDATE jobs SET status='RUNNING',attempt=?,lease=?,updated=?,error=NULL WHERE id=? AND attempt=? AND (status='QUEUED' OR lease<=?)",
                        attempt,now()+leaseMillis,now(),id,attempt-1,now());
                if(n!=1)return null;
                var saved=Arrays.asList(JSON.fromJson(r.getString("checkpoint"),Step[].class));
                append(id,attempt,"start",node+" · AgentScope Harness · 第 "+attempt+" 次执行 · 复用 "+saved.size()+" 条观察记录");
                return new Work(id,attempt,JSON.fromJson(r.getString("sample"),Sample.class),r.getString("mode"),saved);
            }
        });
    }
    boolean renew(Work w){
        return tx(()->write("UPDATE jobs SET lease=? WHERE id=? AND status='RUNNING' AND attempt=? AND lease>?",
                now()+leaseMillis,w.id,w.attempt,now())==1);
    }
    static class Superseded extends RuntimeException {}
    void record(Work w,String name,String detail,List<Step> saved){
        tx(()->{
            if(write("UPDATE jobs SET checkpoint=?,updated=?,lease=? WHERE id=? AND status='RUNNING' AND attempt=? AND lease>?",
                JSON.toJson(saved),now(),now()+leaseMillis,w.id,w.attempt,now())!=1)throw new Superseded();
            append(w.id,w.attempt,name,detail);return null;
        });
    }
    boolean complete(Work w,Report report,String error){
        return tx(()->{
            String status=error==null?"SUCCEEDED":"FAILED";
            int n=write("UPDATE jobs SET report=?,status=?,error=?,updated=?,lease=0 WHERE id=? AND status='RUNNING' AND attempt=? AND lease>?",
                    report==null?null:JSON.toJson(report),status,error,now(),w.id,w.attempt,now());
            if(n==1)append(w.id,w.attempt,error==null?"done":"failed",error==null?"已保存诊断报告":error);
            return n==1;
        });
    }
    void control(String id,String action){
        tx(()->{
            Job old=read(id,true);
            String state=switch(action){
                case "pause" -> Set.of("QUEUED","RUNNING").contains(old.status)?"PAUSED":null;
                case "resume" -> old.status.equals("PAUSED")?"QUEUED":null;
                case "retry" -> old.status.equals("FAILED")?"QUEUED":null;
                case "cancel" -> Set.of("QUEUED","RUNNING","PAUSED").contains(old.status)?"CANCELLED":null;
                default -> null;
            };
            if(state==null)throw new ResponseStatusException(HttpStatus.CONFLICT,"当前状态不能执行该操作");
            write("UPDATE jobs SET status=?,updated=?,lease=0,error=NULL WHERE id=?",state,now(),id);
            append(id,old.attempt,action,state);return null;
        });
    }
    void recoverLocal(){
        if(shared())return;
        tx(()->{
            write("UPDATE jobs SET lease=0 WHERE status='RUNNING'");
            return null;
        });
    }
    private Job map(ResultSet r)throws SQLException{
        return new Job(r.getString("id"),r.getString("title"),r.getString("status"),r.getString("mode"),
            r.getLong("created"),r.getLong("updated"),r.getInt("attempt"),r.getString("error"),JSON.fromJson(r.getString("report"),Report.class));
    }
    private Job read(String id,boolean lock)throws SQLException{
        try(var s=query("SELECT * FROM jobs WHERE id=?"+(lock&&shared()?" FOR UPDATE":""),id);var r=s.executeQuery()){
            if(!r.next())throw new ResponseStatusException(HttpStatus.NOT_FOUND);
            return map(r);
        }
    }
    Job get(String id){return tx(()->read(id,false));}
    List<Job> list(){
        return tx(()->{
            List<Job> jobs=new ArrayList<>();
            try(var s=query("SELECT * FROM jobs ORDER BY created DESC,id DESC LIMIT 100");var r=s.executeQuery()){
                while(r.next())jobs.add(map(r));
            }return jobs;
        });
    }
    List<Event> events(String id,long offset){
        return tx(()->{
            List<Event> out=new ArrayList<>();
            try(var s=query("SELECT * FROM events WHERE id=? AND seq>? ORDER BY seq",id,offset);var r=s.executeQuery()){
                while(r.next())out.add(new Event(r.getLong("seq"),r.getInt("attempt"),r.getString("name"),r.getString("detail"),r.getLong("time")));
            }return out;
        });
    }
    @Override public synchronized void close()throws SQLException{if(shared())pool.close();else db.close();}
}
