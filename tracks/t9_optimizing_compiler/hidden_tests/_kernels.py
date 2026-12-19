"""Cost inputs. Budgets apply to summed dynamic counts and one static image."""
from random import Random

from _cases import case


_rng = Random(6389)
DATA = {i: _rng.randint(-31, 49) for i in range(320)}

KERNELS = {
    'invariant': case('''int main(int n,int a,int b){int s;while(n){
        s=s+(((a+3)*(b-7))^((a-1)*(b+11)))+n; n=n-1;}return s;}''',
                      (713, 13, 22), (181, -73, 81)),
    'pressure': case('''int main(int n,int x,int y,int u,int v,int w){
        while(n){int i=73;while(i){x=(x+y)^i;y=(y+x)>>1;i=i-1;}
        x=x+u;y=y+v;w=w^y;n=n-1;}return x+y+u+v+w;}''',
                     (13, 2, 5, 19, 7, -3), (4, 81, 10, 5, 6, 7)),
    'constant_hash': case('''int main(int n,int x){int a=2*3+1;int b=a*a-17;int s=99-99;
        while(n){int unused=(s+n)*(x+3);int z=x*0+(n-n);x=((x*1+z)*b)^(x>>3);
        s=s+((x+0)^((3*8)-24))+z;n=n-1;}return s+(a*0);}''', (417, 8137), (224, -17)),
    'diamond': case('''int main(int n,int a){int s;while(n){int p=(a+n)^(n<<3);
        if(p&4){s=s+((a+n)^(n*8));}else{s=s-((n+a)^(n<<3));}
        n=n-1;}return s;}''', (519, 17), (280, 123)),
    'scan': case('''int main(int n,int k){int s;while(n>0){n=n-1;
        s=s+mem[n]+mem[(k*2)&255];}return s;}''', (180, 9), (233, 17), mem=DATA),
    'dead': case('''int main(int x,int y){int t=x*7+y;int p=t*13-x;
        mem[0]=t;mem[1]=p;mem[0]=p+1;mem[1]=t+p;
        if(14-2*7){mem[9]=x;mem[10]=7;return p;}mem[0]=x;mem[1]=y;
        int q=(x*17+y)*(x-y);return mem[0]+mem[1];}''', (57, 62), (93, -14), mem=DATA),
    'copies': case('''int main(int n,int a,int b){while(n){int p=a;int q=p;int r=b;
        int t=r; a=t;b=q;int u=a;int v=u; a=v+n;n=n-1;}return a^b;}''',
                   (826, 11, 39), (365, 1, 7)),
    'search': case('''int find(int lo,int hi,int key){if(lo>=hi){return lo;}
        int m=(lo+hi)>>1;if(mem[m]<key){return find(m+1,hi,key);}
        return find(lo,m,key);}int main(int n,int key){return find(0,n,key);}''',
                   (256, 325), (211, 12), (189, -7), (128, 900), mem={i: 3*i for i in range(256)}),
    'stencil': case('''int blend(int a,int b){return (a+b)*4+(a-b);}
        int adjust(int x){return (x^27)+5;}int main(int rows,int w){int s;
        while(rows){rows=rows-1;int j=w;while(j){j=j-1;int p=rows*w+j;
        s=s+adjust(blend(mem[p],mem[p+1]))+mem[300];}}return s;}''',
                    (13, 16), (6, 11), mem=DATA),
    'lcg': case('''int main(int n,int x,int k){int p=(2*k)&254;while(n){
        x=(x*1664525+1013904223+mem[p])&4294967295;
        mem[p+1]=x>>13;n=n-1;}return x;}''', (812, 91, 21), (222, 617, 83), mem=DATA),
    'matrix': case('''int main(int n){int i;while(i<n){int j;while(j<n){int k;int s;
        while(k<n){s=s+mem[i*n+k]*mem[64+k*n+j];k=k+1;}
        mem[128+i*n+j]=s;j=j+1;}i=i+1;}return mem[128];}''', (6,), (4,), mem=DATA),
    'sieve': case('''int main(int n){int i=2;int count;while(i<n){if(!mem[i]){
        count=count+1;int j=i*i;while(j<n){mem[j]=1;j=j+i;}}i=i+1;}return count;}''',
                  (289,), (83,)),
    'sort': case('''int main(int n){while(n>1){int i=1;while(i<n){
        int a=mem[i-1];int b=mem[i];if(a>b){mem[i-1]=b;mem[i]=a;}i=i+1;}n=n-1;}
        return mem[0];}''', (28,), (17,), mem=DATA),
    'horner': case('''int main(int n,int x){int y;while(n){n=n-1;
        y=y*x+mem[n];}return y;}''', (223, 37), (115, -3), mem=DATA),
    'tree': case('''int tree(int i,int n){if(i>=n){return 0;}int v=mem[i];
        int l=tree(2*i+1,n);int r=tree(2*i+2,n);return (v+l)^r;}
        int main(int n){return tree(0,n);}''', (126,), (63,), mem=DATA),
    'popcount': case('''int main(int n){int s;while(n){n=n-1;int x=mem[n];
        while(x){x=x&(x-1);s=s+1;}}return s;}''', (108,), (67,), mem=DATA),
}
