package node

import "fmt"

// NoACLError: the state directory exists but its permissions could not be
// restricted (e.g. exFAT). The node still works; the keys are only as
// private as the file system allows.
type NoACLError struct {
	Dir string
	Err error
}

func (e *NoACLError) Error() string {
	return fmt.Sprintf("could not restrict permissions of %s: %v", e.Dir, e.Err)
}

func (e *NoACLError) Unwrap() error { return e.Err }
