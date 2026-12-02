#ifndef STUB_OBJC_RUNTIME_H
#define STUB_OBJC_RUNTIME_H

#include <Foundation/Foundation.h>

// TransportShim.m 里用到的那几个运行时函数；只给 clang -fsyntax-only 服务。
Class *objc_copyClassList(unsigned int *outCount);
const char *class_getName(Class cls);
Class class_getSuperclass(Class cls);
Class object_getClass(id object);

typedef struct objc_method *Method;
Method *class_copyMethodList(Class cls, unsigned int *outCount);
SEL method_getName(Method method);
const char *sel_getName(SEL selector);
const char *method_getTypeEncoding(Method method);

#endif
