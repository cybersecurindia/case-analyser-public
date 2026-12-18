"""Derive bdetogo_reduced.raw from dfVFS bdetogo.raw: keep only the bytes libbde/libfsfat read while unlocking
(password bde-TEST) and walking/reading every file; zero everything else. Usage: make_bdetogo_reduced.py SRC DST"""
import pybde, pyfsfat, sys, io
src, dst = sys.argv[1], sys.argv[2]
reads = []
class Rec(io.RawIOBase):
    def __init__(s, f): s.f=f
    def seek(s, o, w=0): return s.f.seek(o, w)
    def tell(s): return s.f.tell()
    def read(s, n=-1):
        p=s.f.tell(); d=s.f.read(n); reads.append((p, len(d))); return d
    def get_size(s): return 67108864
    def readable(s): return True
    def seekable(s): return True
f=open(src,'rb'); r=Rec(f)
v=pybde.volume(); v.open_file_object(r); v.set_password("bde-TEST"); v.unlock()
print("size", v.get_size())
head=v.read_buffer_at_offset(512,0); print(head[3:11])
fs=pyfsfat.volume(); fs.open_file_object(v)
def walk(d, p=""):
    for i in range(d.number_of_sub_file_entries):
        e=d.get_sub_file_entry(i); n=e.name; print(p+"/"+n, e.size)
        if e.number_of_sub_file_entries or e.is_directory if hasattr(e,'is_directory') else False: walk(e,p+"/"+n)
        try:
            e.read_buffer(e.size or 0)
        except Exception as x: pass
        try: walk(e, p+"/"+n)
        except Exception: pass
walk(fs.get_root_directory())
data=bytearray(67108864)
for o,l in reads:
    f.seek(o); data[o:o+l]=f.read(l)
open(dst,'wb').write(data)
print(len(reads), sum(l for o,l in reads))
