"""Small bounded test against this job's own loopback only."""
import concurrent.futures,http.client,json,math,sys,time

def run(port,path,requests,clients):
    if not (1024<=port<=65535 and 1<=requests<=200 and 1<=clients<=8 and path.startswith('/') and len(path)<=160):
        raise ValueError('invalid workload')
    def single(_):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
        try:
            begin=time.monotonic()
            c.request('GET',path)
            r=c.getresponse()
            r.read(2048)
            if r.status != 200:return None
            return (time.monotonic()-begin)*1000
        except (OSError,http.client.HTTPException):
            return None
        finally:c.close()
    begin=time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
        timings=sorted(x for x in pool.map(single,range(requests)) if x is not None)
    elapsed=time.monotonic()-begin
    return dict(requests=requests,clients=clients,path=path,errors=requests-len(timings),
                p95_ms=round(timings[math.ceil(.95*len(timings))-1],2) if timings else None,
                rps=round(len(timings)/elapsed,1))

if __name__=='__main__':
    print(json.dumps(run(int(sys.argv[1]),sys.argv[2],int(sys.argv[3]),int(sys.argv[4]))))
