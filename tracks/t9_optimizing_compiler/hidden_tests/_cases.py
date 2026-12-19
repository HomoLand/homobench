"""Each source is compiled once and run with fresh state for every vector."""
from random import Random


def case(source, *args, mem=None):
    return source, [(a, dict(mem or {})) for a in args]


CORE = {
    'control': case('''int main(int x, int y){int z=2;
        if(x<0){z=-x;}else{if(y>=x){z=y-x;}else{z=x+y;}}
        return z*9+(x!=y);}''', (-2, 1), (5, 9), (8, 3), (3, 3)),
    'nested': case('''int main(int n){int s; while(n>0){int j=n; n=n-1;
        if(n==3){continue;} while(j){j=j-1; if(j>6){break;}
        if(j%2){continue;} s=s+10*n+j;} if(s>300){break;}}return s;}''', (0,), (7,), (18,)),
    'recursion': case('''int f(int a,int b){if(!b){return a;}return f(b,a%b);}
        int main(int x,int y){return f(x,y)+f(y,x);}''', (144, 55), (0, 8), (180, 12)),
    'mutual': case('''int a(int n){if(n<=0){return 9;}return b(n-1)+n;}
        int b(int n){if(!n){return 4;}return 3*a(n-1);}
        int main(int x){return a(x)-b(x);}''', (1,), (12,), (19,)),
    'six': case('''int f(int a,int b,int c,int d,int e,int f){
        return a-b*2+c*3-d*5+e*7-f*11;}
        int main(int a,int b,int c,int d,int e,int z){
        return f(9,a,z,d,b,c)-f(e,c,b,a,d,z);}''', (2, -3, 4, 7, 0, 11), (5, 4, 3, 2, 1, 0)),
    'scopes': case('''int g=-7; int h; int step(int v){g=g+v;h=h+1;return g;}
        int main(int g){int a=step(g);if(g){int g=g+2;int a=step(g);mem[0]=a;}
        return a+g*step(3)+h;}''', (0,), (3,), (-4,)),
    'guards': case('''int hits; int touch(){hits=hits+1;mem[1]=hits;return hits;}
        int main(int x){int a=x!=0 && mem[x]==1;int b=a || touch();
        return (x==0 || 10/x>1)+a*10+b*20+hits;}''', (0,), (2,), (3,), mem={2: 1}),
    'wrap': case('''int main(int x,int y){mem[0]=x+y;mem[1]=-x;mem[2]=x*y;
        return ((x-y)^(x<<y))+(x>>y)+(x<y);}''', (2**63-1, 1), (-2**63, -1), (-7, 65), (1234, -4)),
    'quotients': case('''int main(int a,int b){mem[3]=a/b;mem[4]=a%b;
        return (-7/2)*100+(-7%2)*10+a/b-a%b;}''', (-7, 2), (7, -2), (-9, -4),
                      (2**63-1, 3), (-2**63, -1)),
    'evaluation_order': case('''int n;int next(){n=n+1;return n;}
        int pair(int a,int b){return a*100+b;}
        int main(){mem[next()]=pair(next(),next());return n+next()*10+n;}''', ()),
}


SAFETY = {
    'rotate_three': case('''int main(int n,int a,int b,int c){while(n){
        int t=a;a=b;b=c;c=t;n=n-1;}return a*100+b*10+c;}''',
                         (0, 4, 5, 6), (2, 7, 8, 9), (8902, 1, 3, 6)),
    'rotate_four': case('''int main(int n,int a,int b,int c,int d){while(n>0){
        if(n&1){int t=a;a=b;b=c;c=d;d=t;}else{int t=d;d=b;b=a;a=c;c=t;}
        n=n-1;}mem[0]=a;mem[1]=b;mem[2]=c;return d;}''', (13, 5, 3, 2, 8), (4901, 2, 3, 5, 7)),
    'critical_edges': case('''int main(int n,int stop){int x=1;int y=7;
        while(n){n=n-1;if(n&2){x=x+y;if(n==stop){y=x-3;break;}}
        else{y=y^x;if(n&1){continue;}}x=x+2;}return x-y*17;}''', (32, 26), (22, 17), (4711, -1)),
    'dynamic_alias': case('''int main(int i,int j,int n){int s;while(n>0){
        s=s+mem[i];mem[j]=s+n;s=s^mem[i];n=n-1;}return s+mem[j];}''',
                          (5, 4, 8), (4, 4, 4001), (4, 5, 16), mem={4: 13, 5: -7}),
    'strided_stores': case('''int main(int k,int n){int s; int p=(k*2)&1023;
        while(n){mem[2*k+1]=s; s=s+mem[p];mem[2*k+1]=s^n;n=n-1;}
        return mem[p]+s;}''', (9, 0), (9, 4123), (2, 6), mem={18: 73, 4: -99}),
    'call_barrier': case('''int depth;int visit(int i,int n){int v=mem[i];depth=depth+1;
        if(n==0){mem[i]=depth;return v;}int a=visit(i,n-1);mem[i]=mem[i]+a+n;
        return v*7+mem[i]+a;}int main(int i,int j){int t=mem[i];
        int a=visit(j,9);return t+a*mem[i]+depth;}''', (2, 2), (2, 3), mem={2: 13, 3: 4}),
    'wide_live': case('''int main(int a,int b,int c,int d,int e,int f){
        int g=a*b+c;int h=d*e-f;int i=g-h;int j=a+e;int k=j^b;int z=17;
        while(z){if(z&1){a=b+i;d=c+k;g=h*a;}else{c=d+g;h=j+z;i=e^k;}
        if(z&4){b=b+f;j=j+d;k=g+c;}e=e+z;f=f-j;z=z-1;}
        return ((a*b+c*d)^(e*f+g*h))+(i*j-k);}''', (1, 2, 3, 4, 5, 6), (-19, 42, 6, 0, -4, 11)),
    'boolean_paths': case('''int ticks; int inc(int x){ticks=ticks+1;return x%3;}
        int main(int n){int s;while(n>0 && (inc(n) || (n>2 && inc(n+1)))){
        if((!inc(n-1) && (n==1 || 8/(n-1))) || (n&2 && inc(n))){s=s+n;}
        n=n-1;}return s*100+ticks;}''', (0,), (1,), (19,), (30,)),
    'store_dependencies': case('''int f(int a,int b,int c,int d,int e,int f){
        mem[a]=b;int old=mem[c];mem[a]=d;int mid=mem[e];mem[c]=f;
        return old*mid+mem[a];}int main(int i,int j,int k,int x){
        return f(i,17,j,x,k,3)+f(k,9,i,51,j,x);}''', (1, 1, 2, 12), (2, 1, 2, 4), (3, 3, 3, -9)),
}


def fuzz(seed):
    rng = Random(seed)
    op, combine, update = rng.choices(['+', '-', '^', '*', '|'], k=3)
    mask, bias, factor = rng.choice([3, 7, 15]), rng.randrange(2, 31), rng.randrange(2, 9)
    test = rng.choice(['(x^n)&{bias}', 'y<j || (n&1)', '(n%5) && (x!=y)', 'mem[p]>x'])
    extra = rng.choice(['if(n&1){int t=x;x=y;y=t;}', 'mem[p]=mem[p]^j;',
                        'if(x<0){y=y+mem[p];}', 'if(n%7==0){continue;}', 'j=j+(x&&y);'])
    src = f'''int mix(int x,int p){{int v=mem[p]; mem[p]=(v {op} x)+{bias};
        return v {combine} (x*{factor});}}
        int main(int n,int x,int y){{int j;while(n>0){{int p=(n+x)&{mask};
        if({test.format(bias=bias)}){{y=y {update} mix(x,p);}}else{{x=mix(y,p)+n;}}
        j=j+mem[(y+n)&{mask}];x=(x^j)+y;n=n-1;{extra}}}return j^x^y;}}'''
    return src, [((n, rng.randint(-90, 90), rng.randrange(100)),
                  {i: rng.randrange(-100, 100) for i in range(16)}) for n in (0, 13, 1851)]


for _seed in (37, 101, 227, 433, 919):
    SAFETY[f'fuzz_{_seed}'] = fuzz(_seed)
