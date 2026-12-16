# Add a source file under Src/ as a linked resource of the CubeIDE project.
# Usage: python3 add_link.py link.c pacer.c ...
import sys, re, pathlib
p = pathlib.Path(__file__).with_name('.project')
s = p.read_text()
for f in sys.argv[1:]:
    name = f'Application/User/{f}'
    if f'<name>{name}</name>' in s:
        continue
    entry = (f'\t\t<link>\n\t\t\t<name>{name}</name>\n\t\t\t<type>1</type>\n'
             f'\t\t\t<locationURI>$%7BPARENT-1-PROJECT_LOC%7D/Src/{f}</locationURI>\n\t\t</link>\n')
    s = s.replace('\t</linkedResources>', entry + '\t</linkedResources>', 1)
    print('added', name)
p.write_text(s)
