import os,select,socket,sys
s=socket.create_connection(('127.0.0.1',int(sys.argv[1])),timeout=5)
s.settimeout(30)
while True:
    inputs=select.select([0,s],[],[],25)[0]
    if not inputs:break
    if 0 in inputs:
        b=os.read(0,65536)
        if not b:break
        s.sendall(b)
    if s in inputs:
        b=s.recv(65536)
        if not b:break
        sys.stdout.buffer.write(b)
        sys.stdout.buffer.flush()
